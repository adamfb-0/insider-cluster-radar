"""Buy events (PLAN.md §5 cluster rules, widened 2026-12-07): qualifying buys, dedupe,
detection, market-cap estimate, data checks, groups and an explainable score.

A buy event is one or more insiders buying at one issuer: buys chained at most `active_days`
apart, starting at the first `window_days` window worth at least `min_total_usd`. Every event
is stored with its insider group and size band; alert thresholds are decided at the M2 gate
from backtest evidence. A "cluster" in PLAN.md is an event with 3+ insiders.

Sell events (M5) use the same code with `side=SELL` (sides.py): discretionary sales (code S,
not 10b5-1, no sale note), their own config sections, tables and holdings measure (share of
holdings sold). The `Buy` record then holds a sale."""

import json
import math
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from .sides import BUY, SELL, Side
from .store import now

_ENTITY = re.compile(
    r"\b(llc|l\.l\.c|lp|l\.p|inc|corp|corporation|fund|capital|partners|trust|management|"
    r"holdings|advisors|advisers|gp|ltd|limited|s\.?a\.?r\.?l|n\.v|b\.v|ag|company|investments?)\b",
    re.IGNORECASE,
)

SharesLookup = Callable[[int, str], tuple[float | None, str]]
# median market price near a date, for ADS (True) or ordinary-share lines (False)
RefPrice = Callable[[int, date, set[str], bool], tuple[float, float] | None]  # (median, max ratio)


@dataclass
class Buy:
    txn_id: int
    accession: str
    issuer_cik: int
    insider_key: int
    insider_name: str
    role: str
    is_top_role: bool
    counted: bool  # director/officer (per config); False = shown only
    txn_date: date
    available_at: str
    shares: float
    price: float
    value: float
    shares_after: float | None
    is_10b5_1: bool
    security_title: str
    ticker_at_filing: str | None
    footnote_text: str
    owner_ciks: frozenset[int]
    price_is_weighted_avg: bool = False
    price_from_footnote: bool = False
    entities_only: bool = False  # every reporting owner on the filing is an entity, not a person


@dataclass
class BuyEvent:
    issuer_cik: int
    members: list[Buy]  # counted buys
    shown: list[Buy]  # non-counted buys in the same date range (e.g. 10% owners)
    window_start: str
    window_end: str
    n_insiders: int
    total_value: float
    vwap_price: float
    qualified_at: str
    insider_group: str = ""
    size_band: str = ""
    est_market_cap: float | None = None
    est_market_cap_note: str = ""
    score: float = 0.0
    score_breakdown: dict = field(default_factory=dict)
    flags: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 4/A amendments


def resolve_amendments(conn) -> int:
    """Mark original transaction lines replaced by a later 4/A (superseded_by).

    Match the amendment to earlier filings of the same issuer sharing a reporting owner
    (preferring filed_date == dateOfOriginalSubmission). Lines match on (date, shares,
    price) ignoring the code (M0: a 4/A can fix the code); unmatched lines with the same
    line number and date are treated as in-place corrections. Recomputed from scratch.
    """
    with conn:
        conn.execute("UPDATE transactions SET superseded_by=NULL WHERE superseded_by IS NOT NULL")
        owners = defaultdict(set)
        for r in conn.execute("SELECT accession, owner_cik FROM owners"):
            owners[r[0]].add(r[1])
        amends = conn.execute(
            """SELECT accession, issuer_cik, accepted_at, date_of_original_submission
               FROM filings WHERE form_type='4/A' AND parse_status='ok' ORDER BY accepted_at"""
        ).fetchall()
        replaced = 0
        for a in amends:
            earlier = [
                r
                for r in conn.execute(
                    """SELECT accession, filed_date FROM filings WHERE issuer_cik=?
                       AND parse_status='ok' AND accession != ?
                       AND (accepted_at < ? OR (accepted_at = ? AND accession < ?))""",
                    (
                        a["issuer_cik"],
                        a["accession"],
                        a["accepted_at"],
                        a["accepted_at"],
                        a["accession"],
                    ),
                )
                if owners[r["accession"]] & owners[a["accession"]]
            ]
            exact = [r for r in earlier if r["filed_date"] == a["date_of_original_submission"]]
            originals = [r["accession"] for r in (exact or earlier)]
            if not originals:
                continue
            q = ",".join("?" * len(originals))
            orig_lines = conn.execute(
                f"""SELECT id, line_no, txn_date, shares, price FROM transactions
                    WHERE accession IN ({q}) AND superseded_by IS NULL""",
                originals,
            ).fetchall()
            new_lines = conn.execute(
                "SELECT line_no, txn_date, shares, price FROM transactions WHERE accession=?",
                (a["accession"],),
            ).fetchall()
            used: set[int] = set()
            unmatched = []
            for n in new_lines:
                hit = next(
                    (o for o in orig_lines if o["id"] not in used and _same_line(o, n)), None
                )
                if hit:
                    used.add(hit["id"])
                else:
                    unmatched.append(n)
            for n in unmatched:  # in-place correction of shares/price
                hit = next(
                    (
                        o
                        for o in orig_lines
                        if o["id"] not in used
                        and o["line_no"] == n["line_no"]
                        and o["txn_date"] == n["txn_date"]
                    ),
                    None,
                )
                if hit:
                    used.add(hit["id"])
            for oid in used:
                conn.execute(
                    "UPDATE transactions SET superseded_by=? WHERE id=?", (a["accession"], oid)
                )
            replaced += len(used)
    return replaced


def _close(a, b, tol) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol


def _same_line(o, n) -> bool:
    return (
        o["txn_date"] == n["txn_date"]
        and _close(o["shares"], n["shares"], 1e-6)
        and _close(o["price"], n["price"], 1e-4)
    )


# ---------------------------------------------------------------- qualifying buys


def _clean_title(title: str) -> str:
    t = re.sub(r"\([^)]*\)", " ", title)
    return re.sub(r"\b(and|with|including)\b.*\brights?\b.*$", " ", t, flags=re.IGNORECASE)


def title_excluded(title: str | None, cfg: dict) -> bool:
    if not title:
        return False
    t = _clean_title(title)
    return any(
        re.search(p, t, re.IGNORECASE) for p in cfg["qualifying_buy"]["exclude_title_patterns"]
    )


def ticker_unusable(ticker: str | None, cfg: dict) -> bool:
    q = cfg["qualifying_buy"]
    t = (ticker or "").strip().upper()
    if t in {str(x).upper() for x in q["unusable_tickers"]}:
        return True
    return bool(re.fullmatch(q["unusable_ticker_regex"], t))


def _role(o) -> str:
    parts = []
    if o["is_officer"]:
        parts.append(o["officer_title"] or "Officer")
    if o["is_director"]:
        parts.append("Director")
    if o["is_ten_pct"]:
        parts.append("10% owner")
    if o["is_other"]:
        parts.append(o["other_text"] or "Other")
    return ", ".join(parts) or "?"


def load_buys(conn, cfg: dict, side: Side = BUY) -> tuple[dict[int, list[Buy]], Counter]:
    """All qualifying buys (or, with side=SELL, sales) in the database, grouped by issuer, plus
    exclusion counts. Security-title and ticker rules come from qualifying_buy for both."""
    q = cfg[side.qualifying]
    max_lag = cfg["data_checks"]["max_report_lag_days"]
    ins = cfg["insiders"]
    top_re = re.compile(ins["top_role_regex"], re.IGNORECASE)
    codes = q["codes"]
    owners = defaultdict(list)
    for o in conn.execute("SELECT * FROM owners"):
        owners[o["accession"]].append(o)
    footnotes = defaultdict(dict)
    issuers = {r["cik"]: r for r in conn.execute("SELECT * FROM issuers")}
    rows = conn.execute(
        f"""SELECT t.*, f.filed_date FROM transactions t JOIN filings f USING (accession)
            WHERE f.parse_status='ok' AND t.superseded_by IS NULL AND t.acq_disp=?
            AND t.code IN ({",".join("?" * len(codes))})
            ORDER BY t.txn_date, t.available_at, t.id""",
        (side.acq_disp, *codes),
    ).fetchall()
    for r in conn.execute(
        """SELECT fn.* FROM footnotes fn JOIN transactions t USING (accession)
           WHERE t.code IN ({}) GROUP BY fn.accession, fn.fn_id""".format(
            ",".join("?" * len(codes))
        ),
        codes,
    ):
        footnotes[r["accession"]][r["fn_id"]] = r["text"]

    excluded: Counter = Counter()
    buys: list[Buy] = []
    for t in rows:
        iss = issuers.get(t["issuer_cik"])
        reason = None
        if not t["price"] or t["price"] <= 0 or not t["shares"]:
            reason = "no_price"
        elif t["is_10b5_1"] and not q.get("include_10b5_1", False):
            reason = "10b5_1"
        elif side is SELL and t["sale_note"]:
            reason = t["sale_note"]  # sell_to_cover | forced | non_market
        elif t["txn_date"] > (t["filed_date"] or t["available_at"][:10]):
            reason = "trade_after_filing"  # impossible: a typo in the date
        elif (
            date.fromisoformat(t["available_at"][:10]) - date.fromisoformat(t["txn_date"])
        ).days > max_lag:
            reason = "stale_trade_date"
        elif title_excluded(t["security_title"], cfg):
            reason = "security_title"
        elif t["value_usd"] < q["min_value_usd"]:
            reason = "below_min_value"
        elif ticker_unusable(t["ticker_at_filing"], cfg) and not (iss and iss["in_ticker_map"]):
            reason = "no_usable_ticker"
        elif iss and iss["is_fund"]:
            reason = "fund_issuer"
        if reason:
            excluded[reason] += 1
            continue

        os_ = owners[t["accession"]]
        insiders = [
            o
            for o in os_
            if o["is_director"]
            or o["is_officer"]
            or (ins["count_ten_pct_owners"] and o["is_ten_pct"])
            or (ins["count_other"] and o["is_other"])
        ]
        pick = min(insiders or os_, key=lambda o: o["owner_cik"])
        top = any(
            top_re.search(f"{o['officer_title'] or ''} {o['other_text'] or ''}") for o in insiders
        )
        fn_ids = json.loads(t["footnote_ids"] or "[]")
        buys.append(
            Buy(
                txn_id=t["id"],
                accession=t["accession"],
                issuer_cik=t["issuer_cik"],
                insider_key=pick["owner_cik"],
                insider_name=pick["name"],
                role=_role(pick),
                is_top_role=top,
                counted=bool(insiders),
                txn_date=date.fromisoformat(t["txn_date"]),
                available_at=t["available_at"],
                shares=t["shares"],
                price=t["price"],
                value=t["value_usd"],
                shares_after=t["shares_after"],
                is_10b5_1=bool(t["is_10b5_1"]),
                security_title=t["security_title"] or "",
                ticker_at_filing=t["ticker_at_filing"],
                footnote_text=" ".join(footnotes[t["accession"]].get(i, "") for i in fn_ids),
                owner_ciks=frozenset(o["owner_cik"] for o in os_),
                entities_only=all(_ENTITY.search(o["name"] or "") for o in os_),
                price_is_weighted_avg=bool(t["price_is_weighted_avg"]),
                price_from_footnote=bool(t["price_from_footnote"]),
            )
        )

    kept, dupes = dedupe_buys(buys)
    excluded["duplicate"] += dupes
    by_issuer: dict[int, list[Buy]] = defaultdict(list)
    for b in kept:
        by_issuer[b.issuer_cik].append(b)
    return dict(by_issuer), excluded


def dedupe_buys(buys: list[Buy]) -> tuple[list[Buy], int]:
    """The same purchase (same date, shares and price) reported in two filings counts once
    (keep the earliest) when the filings share a reporting owner, or when one filing's owners
    are all entities and the other's are not (a person and their own fund/entity). Two
    different people buying identical amounts both count."""
    groups = defaultdict(list)
    for b in buys:
        groups[(b.issuer_cik, b.txn_date, round(b.shares, 6), round(b.price, 4))].append(b)
    kept, dropped = [], 0
    for g in groups.values():
        g.sort(key=lambda b: (b.available_at, b.txn_id))
        keep: list[Buy] = []
        for b in g:
            if any(
                k.accession != b.accession
                and (k.owner_ciks & b.owner_ciks or k.entities_only != b.entities_only)
                for k in keep
            ):
                dropped += 1
            else:
                keep.append(b)
        kept.extend(keep)
    kept.sort(key=lambda b: (b.txn_date, b.available_at, b.txn_id))
    return kept, dropped


# ---------------------------------------------------------------- detection


def _qualifies(window: list[Buy], c: dict) -> bool:
    return (
        len({b.insider_key for b in window}) >= c["min_insiders"]
        and sum(b.value for b in window) >= c["min_total_usd"]
    )


def _qualified_at(window: list[Buy], c: dict) -> str:
    """Earliest moment the window met the rules using only filings public by then."""
    seen: list[Buy] = []
    for b in sorted(window, key=lambda b: b.available_at):
        seen.append(b)
        if _qualifies(seen, c):
            return b.available_at
    raise AssertionError("window does not qualify")


def insider_group(n: int, bounds: list[int]) -> str:
    """Bounds [1, 2, 3, 4, 6] give "1", "2", "3", "4-5", "6+"."""
    i = max(k for k, lo in enumerate(bounds) if n >= lo)
    lo = bounds[i]
    if i == len(bounds) - 1:
        return f"{lo}+"
    hi = bounds[i + 1] - 1
    return str(lo) if hi == lo else f"{lo}-{hi}"


def _usd(x: float) -> str:
    return f"${x / 1e6:g}M" if x >= 1e6 else f"${x / 1e3:g}k"


def size_band(total: float, bands: list[float]) -> str:
    """Bands [100k, 250k, ...] give "$100k-$250k", ..., "$100M+"."""
    i = max((k for k, lo in enumerate(bands) if total >= lo), default=0)
    if i == len(bands) - 1:
        return f"{_usd(bands[i])}+"
    return f"{_usd(bands[i])}-{_usd(bands[i + 1])}"


def detect_issuer(buys: list[Buy], cfg: dict, side: Side = BUY) -> list[BuyEvent]:
    c = cfg[side.event_cfg]
    counted = [b for b in buys if b.counted]
    shown_all = [b for b in buys if not b.counted]
    segments: list[list[Buy]] = []
    for b in counted:
        if segments and (b.txn_date - segments[-1][-1].txn_date).days <= c["active_days"]:
            segments[-1].append(b)
        else:
            segments.append([b])

    out = []
    for seg in segments:
        windows = []
        for s in range(len(seg)):
            win = [b for b in seg[s:] if (b.txn_date - seg[s].txn_date).days <= c["window_days"]]
            if _qualifies(win, c):
                windows.append((s, win))
        if not windows:
            continue
        members = seg[windows[0][0] :]
        start, end = members[0].txn_date, members[-1].txn_date
        shares = sum(b.shares for b in members)
        total = sum(b.value for b in members)
        n = len({b.insider_key for b in members})
        out.append(
            BuyEvent(
                issuer_cik=members[0].issuer_cik,
                members=members,
                shown=[b for b in shown_all if start <= b.txn_date <= end],
                window_start=start.isoformat(),
                window_end=end.isoformat(),
                n_insiders=n,
                total_value=round(total, 2),
                vwap_price=total / shares,
                qualified_at=min(_qualified_at(w, c) for _, w in windows),
                insider_group=insider_group(n, c["insider_groups"]),
                size_band=size_band(total, c["size_bands_usd"]),
            )
        )
    return out


def holdings_increase(members: list[Buy], cap: float) -> float | None:
    """Average over insiders of (shares bought in the event / shares owned before the first
    buy), each capped. Lines without shares_after are skipped."""
    per = defaultdict(list)
    for b in members:
        per[b.insider_key].append(b)
    vals = []
    for bs in per.values():
        first = min(bs, key=lambda b: (b.txn_date, b.available_at))
        if first.shares_after is None:
            continue
        before = first.shares_after - first.shares
        bought = sum(b.shares for b in bs)
        vals.append(cap if before <= 0 else min(bought / before, cap))
    return sum(vals) / len(vals) if vals else None


def holdings_sold(members: list[Buy], cap: float) -> float | None:
    """Average over insiders of (shares sold in the event / shares held before the first sale),
    each capped. Lines without shares_after are skipped."""
    per = defaultdict(list)
    for b in members:
        per[b.insider_key].append(b)
    vals = []
    for bs in per.values():
        first = min(bs, key=lambda b: (b.txn_date, b.available_at))
        if first.shares_after is None:
            continue
        before = first.shares_after + first.shares
        sold = sum(b.shares for b in bs)
        if before > 0:
            vals.append(min(sold / before, cap))
    return sum(vals) / len(vals) if vals else None


def _offering_reasons(ev: BuyEvent, cfg: dict) -> list[str]:
    """Hints that the shares were bought from the company (IPO, follow-on, private placement)
    rather than on the open market. Form 4 uses code P for both."""
    pp_re = re.compile(cfg["offering"]["footnote_regex"], re.IGNORECASE)
    reasons = []
    if any(pp_re.search(b.footnote_text) for b in ev.members):
        reasons.append("footnote")
    if ev.n_insiders >= 2 and len({(b.txn_date, round(b.price, 4)) for b in ev.members}) == 1:
        reasons.append("several insiders, same day and price")
    if ev.total_value >= cfg["data_checks"]["round_price_min_usd"] and all(
        b.price == round(b.price) for b in ev.members
    ):
        reasons.append("whole-dollar price on a large buy")
    return reasons


def _px(x: float) -> str:
    return f"${x:,.2f}" if x >= 1 else f"${x:.4f}"  # sub-dollar prices keep 4 decimals


def _suspect_prices(ev: BuyEvent, cfg: dict, ref_price: RefPrice | None) -> list[str]:
    """Buy lines priced far from the issuer's other market-price Form 4 lines (likely a typo,
    e.g. $203 for $2.03). Uses SEC data only."""
    if ref_price is None:
        return []
    ads_re = re.compile(cfg["market_cap"]["ads_title_regex"], re.IGNORECASE)
    accs = {b.accession for b in ev.members}
    out = []
    for b in ev.members:
        hit = ref_price(ev.issuer_cik, b.txn_date, accs, bool(ads_re.search(b.security_title)))
        if hit is None:
            continue
        ref, mx = hit
        if ref and not (1 / mx <= b.price / ref <= mx):
            out.append(f"{b.txn_date} {_px(b.price)} vs {_px(ref)}")
    return out


def enrich_and_score(
    ev: BuyEvent,
    cfg: dict,
    shares_lookup: SharesLookup,
    issuer,
    ref_price: RefPrice | None = None,
    side: Side = BUY,
) -> None:
    s, mc, dc = cfg[side.score_cfg], cfg["market_cap"], cfg["data_checks"]
    q = cfg[side.qualifying]
    impossible = None

    if any(re.search(mc["ads_title_regex"], b.security_title, re.IGNORECASE) for b in ev.members):
        ev.est_market_cap_note = (
            f"unknown: {'bought' if side is BUY else 'sold'} ADSs (ratio unknown)"
        )
    else:
        sh, note = shares_lookup(ev.issuer_cik, ev.qualified_at)
        if sh and ev.total_value / (sh * ev.vwap_price) * 100 > mc["max_plausible_buy_pct"]:
            ev.est_market_cap_note = f"unknown: implausible share count ({sh:,.0f}, {note})"
        elif sh and sh * ev.vwap_price > mc["max_plausible_usd"]:
            # e.g. the dollar total entered as the price; no company is worth this much
            impossible = f"est. market cap ${sh * ev.vwap_price / 1e12:,.0f}T is impossible"
            ev.est_market_cap_note = f"unknown: implausible market cap ({impossible})"
        elif sh:
            ev.est_market_cap = sh * ev.vwap_price
            ev.est_market_cap_note = f"estimate (insider price) from {note}"
        else:
            ev.est_market_cap_note = note

    w10 = q.get("weight_10b5_1", 1)
    eff_total = sum(b.value * (w10 if b.is_10b5_1 else 1) for b in ev.members)
    measure = holdings_increase if side is BUY else holdings_sold
    hold = measure(ev.members, s["holdings_cap"])
    pct = ev.total_value / ev.est_market_cap * 100 if ev.est_market_cap else None
    bd = {
        "insiders": s["insider_weight"] * (ev.n_insiders - s["insider_baseline"]),
        "size": s["size_weight"] * (math.log10(max(eff_total, 1)) - s["size_offset_log10"]),
        "ceo_cfo_chair": s["top_role_bonus"] if any(b.is_top_role for b in ev.members) else 0.0,
        "holdings": s["holdings_weight"] * hold if hold is not None else 0.0,
    }
    if pct is not None:
        bd["mcap_pct"] = s["mcap_pct_weight"] * min(pct, s["mcap_pct_cap"])
    ev.score_breakdown = {k: round(v, 2) for k, v in bd.items()}
    ev.score = round(sum(bd.values()), 2)

    offering = _offering_reasons(ev, cfg) if side is BUY else []
    suspect = _suspect_prices(ev, cfg, ref_price) + ([impossible] if impossible else [])
    cap = dc.get("max_plausible_event_usd")
    if cap and ev.total_value > cap:  # M5: a typo'd price with no reference prices to catch it
        suspect.append(f"total ${ev.total_value / 1e9:,.1f}B is over the ${cap / 1e9:,.0f}B cap")
    lag = max((date.fromisoformat(b.available_at[:10]) - b.txn_date).days for b in ev.members)
    ev.flags = {
        side.pct_col: round(pct, 3) if pct is not None else None,
        side.holdings_col: round(hold, 3) if hold is not None else None,
    }
    if side is BUY:
        ev.flags |= {
            "possible_offering": bool(offering),
            "offering_reason": "; ".join(offering) or None,
        }
    ev.flags |= {
        "price_suspect": suspect or None,
        "late_report_days": lag if lag > dc["late_report_days"] else None,
        "foreign_private_issuer": bool(issuer and issuer["is_foreign_private_issuer"]),
        "includes_10b5_1": any(b.is_10b5_1 for b in ev.members),
        "weighted_avg_prices": sum(b.price_is_weighted_avg for b in ev.members),
        "price_from_footnote": sum(b.price_from_footnote for b in ev.members),
        f"not_counted_{side.noun}s": len(ev.shown),
    }


def detect_all(
    buys_by_issuer: dict[int, list[Buy]],
    cfg: dict,
    shares_lookup: SharesLookup,
    issuers: dict,
    ref_price: RefPrice | None = None,
    side: Side = BUY,
) -> list[BuyEvent]:
    out = []
    for cik, buys in buys_by_issuer.items():
        for ev in detect_issuer(buys, cfg, side):
            enrich_and_score(ev, cfg, shares_lookup, issuers.get(cik), ref_price, side)
            out.append(ev)
    return out


def mark_buy_overlap(conn, events: list[BuyEvent], days: int) -> int:
    """Flag sell events whose issuer has a buy event within `days` of the sell window
    (mixed signals are shown, not resolved). Returns how many were flagged."""
    buys = defaultdict(list)
    for r in conn.execute("SELECT issuer_cik, window_start, window_end FROM buy_events"):
        buys[r["issuer_cik"]].append((date.fromisoformat(r["window_start"]),
                                      date.fromisoformat(r["window_end"] or r["window_start"])))  # fmt: skip
    n = 0
    for ev in events:
        lo = date.fromisoformat(ev.window_start).toordinal() - days
        hi = date.fromisoformat(ev.window_end).toordinal() + days
        hit = [f"{a}..{b}" for a, b in buys.get(ev.issuer_cik, [])
               if a.toordinal() <= hi and b.toordinal() >= lo]  # fmt: skip
        ev.flags["buy_overlap"] = hit or None
        n += bool(hit)
    return n


# ---------------------------------------------------------------- persistence


def save_events(conn, events: list[BuyEvent], side: Side = BUY) -> dict:
    E, M = side.events, side.members
    counts = {"events": len(events), "new": 0}
    keep = set()
    with conn:
        for ev in events:
            row = conn.execute(
                f"SELECT id FROM {E} WHERE issuer_cik=? AND window_start=?",
                (ev.issuer_cik, ev.window_start),
            ).fetchone()
            vals = (
                ev.window_end, ev.n_insiders, ev.insider_group, ev.total_value, ev.size_band,
                ev.vwap_price, ev.est_market_cap, ev.est_market_cap_note,
                ev.flags[side.pct_col], ev.flags[side.holdings_col], ev.score,
                json.dumps(ev.score_breakdown), json.dumps(ev.flags), ev.qualified_at, now(),
            )  # fmt: skip
            if row:
                eid = row["id"]
                conn.execute(
                    f"""UPDATE {E} SET window_end=?, n_insiders=?, insider_group=?,
                       total_value=?, size_band=?, vwap_price=?, est_market_cap=?,
                       est_market_cap_note=?, {side.pct_col}=?, {side.holdings_col}=?,
                       score=?, score_breakdown=?, flags=?, qualified_at=?, updated_at=?
                       WHERE id=?""",
                    (*vals, eid),
                )
            else:
                eid = conn.execute(
                    f"""INSERT INTO {E}(window_end, n_insiders, insider_group, total_value,
                       size_band, vwap_price, est_market_cap, est_market_cap_note,
                       {side.pct_col}, {side.holdings_col}, score, score_breakdown, flags,
                       qualified_at, updated_at, issuer_cik, window_start, first_detected_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (*vals, ev.issuer_cik, ev.window_start, now()),
                ).lastrowid
                counts["new"] += 1
            keep.add(eid)
            conn.execute(f"DELETE FROM {M} WHERE event_id=?", (eid,))
            conn.executemany(
                f"INSERT INTO {M} VALUES (?,?,?)",
                [(eid, b.txn_id, 1) for b in ev.members] + [(eid, b.txn_id, 0) for b in ev.shown],
            )
        stale = [
            r["id"]
            for r in conn.execute(f"SELECT id FROM {E} WHERE alert_state IS NULL")
            if r["id"] not in keep
        ]
        for eid in stale:
            conn.execute(f"DELETE FROM {M} WHERE event_id=?", (eid,))
            conn.execute(f"DELETE FROM {E} WHERE id=?", (eid,))
        counts["removed"] = len(stale)
    return counts


def mark_historical(conn, side: Side = BUY) -> int:
    """Events that qualified up to the end of the newest loaded data set quarter
    (meta history_cutoff) are historical: past data, never alerted."""
    from .store import get_meta

    cutoff = get_meta(conn, "history_cutoff") or ""
    with conn:
        conn.execute(
            f"UPDATE {side.events} SET historical = CASE WHEN qualified_at <= ? THEN 1 ELSE 0 END",
            (cutoff,),
        )
    return conn.execute(f"SELECT COUNT(*) FROM {side.events} WHERE historical=1").fetchone()[0]


def ref_price_lookup(conn, cfg: dict) -> RefPrice:
    """Median price of the issuer's market-price Form 4 lines (P/S/F) within price_ref_days of
    a date, from filings other than the event's own; if there are none, within
    price_ref_fallback_days (issuers that file rarely). Returns (median, allowed ratio): the
    fallback window allows a larger ratio, because real prices can move 3-5x in a year
    (typos are 10x or more). ADS and ordinary-share lines are compared only with their own
    kind (one ADS can be several shares)."""
    dc = cfg["data_checks"]
    codes = dc["price_ref_codes"]
    spans = {
        dc["price_ref_days"]: dc["price_max_ratio"],
        dc.get("price_ref_fallback_days", dc["price_ref_days"]): dc.get(
            "price_max_ratio_fallback", dc["price_max_ratio"]
        ),
    }
    ads_re = re.compile(cfg["market_cap"]["ads_title_regex"], re.IGNORECASE)

    def lookup(cik: int, d: date, exclude: set[str], ads: bool) -> float | None:
        for span, ratio in spans.items():
            ref = _median_near(cik, d, exclude, ads, span)
            if ref is not None:
                return ref, ratio
        return None

    def _median_near(cik: int, d: date, exclude: set[str], ads: bool, span: int):
        rows = conn.execute(
            f"""SELECT price, accession, security_title FROM transactions WHERE issuer_cik=?
                AND code IN ({",".join("?" * len(codes))}) AND price > 0
                AND superseded_by IS NULL AND txn_date BETWEEN ? AND ?""",
            (cik, *codes, date.fromordinal(d.toordinal() - span).isoformat(),
             date.fromordinal(d.toordinal() + span).isoformat()),
        ).fetchall()  # fmt: skip
        prices = [
            r["price"]
            for r in rows
            if r["accession"] not in exclude
            and bool(ads_re.search(r["security_title"] or "")) == ads
        ]
        return statistics.median(prices) if prices else None

    return lookup


def run_detection(
    conn, cfg: dict, client=None, log=None, fetch_since: str | None = None, side: Side = BUY
) -> dict:
    """Resolve amendments, find buy (or sell) events, fetch issuer data for them (if a client is
    given; with fetch_since, only for events whose last trade is on or after that date), re-run
    with that data, save, and mark historical events."""
    from .issuers import ensure_issuer_data, shares_at

    replaced = resolve_amendments(conn)

    def lookup(cik, at):
        return shares_at(conn, cik, at, cfg)

    ref = ref_price_lookup(conn, cfg)

    def once():
        issuers = {r["cik"]: r for r in conn.execute("SELECT * FROM issuers")}
        buys, excluded = load_buys(conn, cfg, side)
        return detect_all(buys, cfg, lookup, issuers, ref, side), buys, excluded

    events, buys, excluded = once()
    fetched = {}
    ciks = {e.issuer_cik for e in events if not fetch_since or e.window_end >= fetch_since}
    if client is not None and ciks:
        fetched = ensure_issuer_data(conn, client, cfg, ciks, log)
        events, buys, excluded = once()
    if side is SELL:
        overlap = mark_buy_overlap(conn, events, cfg[side.event_cfg]["buy_overlap_days"])
    saved = save_events(conn, events, side)
    if side is SELL:
        saved["buy_overlap"] = overlap
    saved["historical"] = mark_historical(conn, side)
    from .categories import assign_categories
    from .manual_prices import has_imports, refresh_returns

    if has_imports(conn):  # event dates may have changed; returns follow
        saved["returns"] = refresh_returns(conn, cfg, sides=(side,))
    saved["categories"] = assign_categories(conn, cfg, side)
    return {
        "amendment_lines_replaced": replaced,
        f"qualifying_{side.noun}s": sum(len(v) for v in buys.values()),
        f"qualifying_{side.noun}s_counted": sum(b.counted for v in buys.values() for b in v),
        "excluded": dict(excluded),
        **fetched,
        **saved,
    }
