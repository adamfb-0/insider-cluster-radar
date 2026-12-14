"""M3 alerts: labelled event alerts, daily digest and health alerts, sent with a Telegram bot.

Labels (config `alerts`, chosen 2026-12-08): "Cluster buy" = 3+ directors/officers;
"Large buy" = $5M+ of counted buys. An event with either label is alerted once when it first
has one ("new"), and again only when it grows: another insider joins or it gains a label.
Every decision is stored in `alerts`, so nothing is sent twice. Events whose newest filing is
older than `max_age_hours`, or older than the first alert run, get a silent baseline instead.
Alerts are informational; no prices or returns are used or shown.

M5 Part D: sell events get their own labels (config `sell_alerts`): "Conviction sell" = 3+
directors/officers who sold on average 30%+ of their holdings; "Big sell" = $5M+ by 1-2
insiders. They go to a separate bot (TELEGRAM_SELL_BOT_TOKEN), with their own daily digest.
Rows in `alerts` carry `side` (buy | sell)."""

import html
import json
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import store
from .backtest import exclusion_reason
from .form4 import ET_ZONE
from .sides import BUY, SELL, Side

LABELS = {"cluster": "Cluster buy", "large": "Large buy",
          "conviction": "Conviction sell", "big": "Big sell"}  # fmt: skip
SENT = ("sent", "dry_run", "baseline")  # statuses that count as "already handled"
TELEGRAM_LIMIT = 4096


class AlertError(Exception):
    pass


# ---------------------------------------------------------------- senders


class Telegram:
    """Bot API sendMessage. Errors never include the token (Actions logs can be public)."""

    def __init__(self, token: str, chat_id: str, transport: httpx.BaseTransport | None = None):
        self.token, self.chat_id = token, chat_id
        self._client = httpx.Client(timeout=20, transport=transport)

    @classmethod
    def from_env(cls, side: Side = BUY) -> "Telegram | None":
        """The buy bot, or for sells the separate sell bot (its own token; its own chat id, or
        the buy chat id). No sell token: None (dry run), never the buy bot."""
        env = os.environ.get
        if side is SELL:
            token = env("TELEGRAM_SELL_BOT_TOKEN")
            chat = env("TELEGRAM_SELL_CHAT_ID") or env("TELEGRAM_CHAT_ID")
        else:
            token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
        return cls(token, chat) if token and chat else None

    def _clean(self, text: str) -> str:
        return text.replace(self.token, "<token>")

    def send(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        body = {"chat_id": self.chat_id, "text": text[:TELEGRAM_LIMIT], "parse_mode": "HTML",
                "disable_web_page_preview": True}  # fmt: skip
        try:
            r = self._client.post(url, json=body)
        except httpx.HTTPError as e:
            raise AlertError(self._clean(f"Telegram: {e!r}")) from None
        if r.status_code != 200:
            raise AlertError(self._clean(f"Telegram HTTP {r.status_code}: {r.text[:300]}"))


Sender = Callable[[str], None] | None  # None = dry run (no Telegram secrets): log only


def _deliver(send: Sender, text: str, log) -> tuple[str, str | None]:
    if send is None:
        if log:
            log("[dry run, no Telegram secrets]\n" + text)
        return "dry_run", None
    try:
        send(text)
        return "sent", None
    except AlertError as e:
        return "failed", str(e)


def _record(conn, kind, status, message=None, error=None, ev=None, labels=None,
            side: Side = BUY) -> None:  # fmt: skip
    with conn:
        conn.execute(
            """INSERT INTO alerts(kind, event_id, issuer_cik, window_start, labels, n_insiders,
               total_value, created_at, status, error, message, side)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                kind, ev["id"] if ev else None, ev["issuer_cik"] if ev else None,
                ev["window_start"] if ev else None,
                json.dumps(labels) if labels is not None else None,
                ev["n_insiders"] if ev else None, ev["total_value"] if ev else None,
                store.now(), status, error, message, side.name,
            ),
        )  # fmt: skip


# ---------------------------------------------------------------- formatting


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


def money(x: float | None) -> str:
    if x is None:
        return "?"
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= div:
            return f"${x / div:.2f}{unit}" if unit != "k" else f"${x / div:.0f}k"
    return f"${x:.0f}"


def _dates(a: str, b: str) -> str:
    da, db = datetime.fromisoformat(a), datetime.fromisoformat(b)
    if a == b:
        return f"{da:%b} {da.day}"
    if (da.year, da.month) == (db.year, db.month):
        return f"{da:%b} {da.day}–{db.day}"
    return f"{da:%b} {da.day}–{db:%b} {db.day}"


def _role(m) -> str:
    if m["officer_title"]:
        return m["officer_title"]
    if m["is_director"]:
        return "Director"
    return "10% owner" if m["is_ten_pct"] else "Other"


def per_insider(members, side: Side = BUY) -> list[dict]:
    """Group an event's buy lines by insider (in order of first buy): total value, average
    price, number of lines and holdings increase (shares bought / owned before the first buy).
    For sales: the share of holdings sold (shares sold / owned before the first sale)."""
    sign = -1 if side is BUY else 1
    out: dict[str, dict] = {}
    for m in members:
        key = m["owner_name"] or "?"
        p = out.setdefault(key, {"name": key, "role": _role(m), "value": 0.0, "shares": 0.0,
                                 "n": 0, "before": None})  # fmt: skip
        if p["n"] == 0 and m["shares_after"] is not None and m["shares"]:
            p["before"] = m["shares_after"] + sign * m["shares"]
        p["value"] += m["value_usd"] or 0
        p["shares"] += m["shares"] or 0
        p["n"] += 1
    for p in out.values():
        p["avg_price"] = p["value"] / p["shares"] if p["shares"] else 0.0
        p["increase"] = p["shares"] / p["before"] if p["before"] and p["before"] > 0 else None
    return list(out.values())


def event_labels(ev, cfg: dict, side: Side = BUY) -> list[str]:
    if side is SELL:
        s, n = cfg["sell_alerts"], ev["n_insiders"] or 0
        held = ev["avg_holdings_sold"]
        out = []
        if n >= s["conviction_min_insiders"] and (held or 0) >= s["conviction_min_holdings_sold"]:
            out.append("conviction")
        if n <= s["big_max_insiders"] and (ev["total_value"] or 0) >= s["big_min_total_usd"]:
            out.append("big")
        return out
    a = cfg["alerts"]
    out = []
    if (ev["n_insiders"] or 0) >= a["cluster_min_insiders"]:
        out.append("cluster")
    if (ev["total_value"] or 0) >= a["large_min_total_usd"]:
        out.append("large")
    return out


def excluded(ev, cfg: dict, side: Side = BUY) -> str | None:
    a = cfg["sell_alerts" if side is SELL else "alerts"]
    rule = {"min_insiders": 1, "exclude": a["exclude"], "sub_dollar_price": a["sub_dollar_price"]}
    return exclusion_reason(ev, rule)


def format_event(conn, ev, labels: list[str], kind: str, prev: dict | None, cfg: dict,
                 side: Side = BUY) -> str:  # fmt: skip
    e = html.escape
    sell = side is SELL
    members = store.event_members(conn, ev["id"], side.members)
    counted = [m for m in members if m["counted"]]
    ticker = ev["ticker"] or next((m["ticker_at_filing"] for m in members), None) or "?"
    lab = " + ".join(LABELS[x] for x in labels)
    if kind == "grew":
        what = []
        if prev and ev["n_insiders"] > (prev["n_insiders"] or 0):
            what.append(f"now {ev['n_insiders']} insiders (was {prev['n_insiders']})")
        gained = [LABELS[x] for x in labels if prev and x not in prev["labels"]]
        if gained:
            what.append("now " + " + ".join(gained))
        head = f"{'📉' if sell else '📈'} <b>Grew: {e(lab)}</b> · " + e("; ".join(what) or "updated")
    else:
        head = f"{'🔴' if sell else '🟢'} <b>New: {e(lab)}</b>"
    pct = ev[side.pct_col]
    lines = [
        head,
        f"<b>{e(ev['name'] or str(ev['issuer_cik']))} ({e(ticker)})</b>",
        f"{ev['n_insiders']} insider{'s' if ev['n_insiders'] != 1 else ''} {'sold' if sell else 'bought'} "
        f"{money(ev['total_value'])}, {_dates(ev['window_start'], ev['window_end'])}"
        + (f" · ≈{pct:.2f}% of est. market cap" if pct is not None else ""),
    ]
    shown = cfg["alerts"]["max_members_shown"]
    people = per_insider(counted, side)
    for p in people[:shown]:
        if p["increase"] is None:
            inc = ""
        elif sell:
            inc = f" (−{min(p['increase'], 1):.0%} of holdings)"
        else:
            inc = f" (+{p['increase']:.0%} holdings)"
        buys = f", {p['n']} {side.noun}s" if p["n"] > 1 else ""
        lines.append(
            f"• {e(p['role'])} {e(p['name'])}: {money(p['value'])} @ ${p['avg_price']:.2f}"
            f"{buys}{inc}"
        )
    if len(people) > shown:
        lines.append(f"• … and {len(people) - shown} more insiders")
    others = [m for m in members if not m["counted"]]
    if others:
        lines.append(f"Also {len(others)} {side.noun}(s) by 10% owners/others (not counted).")
    bd = json.loads(ev["score_breakdown"] or "{}")
    lines.append(
        f"Score {ev['score']:.1f} (" + ", ".join(f"{k} {v:+.1f}" for k, v in bd.items()) + ")"
    )
    flags = json.loads(ev["flags"] or "{}")
    if sell:
        lines.append("Open-market sales only (no 10b5-1 plan, tax-withholding or forced sales).")
        if flags.get("buy_overlap"):
            lines.append("⚠️ insiders also bought here within 30 days (buy event)")
    if flags.get("late_report_days"):
        lines.append(f"⚠️ reported {flags['late_report_days']} days after the trade")
    accs = sorted({m["accession"] for m in counted}, reverse=True)[:5]
    links = " ".join(f'<a href="{store.edgar_url(ev["issuer_cik"], a)}">{i}</a>'
                     for i, a in enumerate(accs, 1))  # fmt: skip
    lines.append(f"EDGAR: {links}")
    return "\n".join(lines)


# ---------------------------------------------------------------- event alerts


def _last_state(conn, event_id: int, side: Side = BUY) -> dict | None:
    r = conn.execute(
        f"""SELECT kind, status, labels, n_insiders FROM alerts WHERE event_id = ? AND side = ?
            AND status IN ({",".join("?" * len(SENT))}) ORDER BY id DESC LIMIT 1""",
        (event_id, side.name, *SENT),
    ).fetchone()
    if not r:
        return None
    return {"status": r["status"], "labels": json.loads(r["labels"] or "[]"),
            "n_insiders": r["n_insiders"]}  # fmt: skip


def _predecessor(conn, ev, side: Side = BUY) -> int | None:
    """An earlier row of the same event: re-detection moved window_start (a late filing with an
    earlier buy), so the event got a new row while the alerted one was kept."""
    r = conn.execute(
        f"""SELECT id FROM {side.events} WHERE issuer_cik = ? AND id != ?
           AND alert_state IN ('alerted', 'baseline')
           AND window_start <= ? AND window_end >= ? ORDER BY id DESC LIMIT 1""",
        (ev["issuer_cik"], ev["id"], ev["window_end"], ev["window_start"]),
    ).fetchone()
    return r["id"] if r else None


def _newest_filing(conn, event_id: int, side: Side = BUY) -> str | None:
    r = conn.execute(
        f"""SELECT MAX(t.available_at) FROM {side.members} m
           JOIN transactions t ON t.id = m.transaction_id WHERE m.event_id = ? AND m.counted = 1""",
        (event_id,),
    ).fetchone()
    return r[0]


def process_events(conn, cfg: dict, send: Sender, now: datetime | None = None, log=None,
                   side: Side = BUY) -> dict:  # fmt: skip
    """Send new/grew alerts for labelled events. Returns counts. Sell alerts keep their own
    start time, so the first run with sells baselines what is already there."""
    now = now or datetime.now(UTC)
    a = cfg["sell_alerts" if side is SELL else "alerts"]
    ev_cfg = cfg[side.event_cfg]
    meta_key = "sell_alerts_started_at" if side is SELL else "alerts_started_at"
    started = store.get_meta(conn, meta_key)
    if not started:
        started = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        with conn:
            store.set_meta(conn, meta_key, started)
    oldest = max(_ts(started), now - timedelta(hours=a["max_age_hours"]))
    counts = {"new": 0, "grew": 0, "baseline": 0, "failed": 0, "excluded": 0}
    since = (now - timedelta(days=ev_cfg["active_days"] + 30)).date().isoformat()
    rows = conn.execute(
        f"""SELECT e.*, i.ticker, i.name FROM {side.events} e LEFT JOIN issuers i ON i.cik = e.issuer_cik
           WHERE e.window_end >= ? AND COALESCE(e.alert_state, '') != 'superseded'
           ORDER BY e.qualified_at""",
        (since,),
    ).fetchall()
    for ev in rows:
        labels = event_labels(ev, cfg, side)
        if not labels:
            continue
        if excluded(ev, cfg, side):
            counts["excluded"] += 1
            continue
        prev = _last_state(conn, ev["id"], side)
        if prev is None and (pred := _predecessor(conn, ev, side)) is not None:
            prev = _last_state(conn, pred, side)
            with conn:
                conn.execute(f"UPDATE {side.events} SET alert_state='superseded' WHERE id=?", (pred,))
        if (
            prev
            and ev["n_insiders"] <= (prev["n_insiders"] or 0)
            and set(labels) <= set(prev["labels"])
        ):
            continue  # nothing new (also: insiders removed by a 4/A)
        newest = _newest_filing(conn, ev["id"], side)
        if newest is None or _ts(newest) < oldest:
            _record(conn, "baseline", "baseline", ev=ev, labels=labels, side=side)
            with conn:
                conn.execute(
                    f"UPDATE {side.events} SET alert_state = COALESCE(alert_state, 'baseline') "
                    "WHERE id = ?", (ev["id"],))  # fmt: skip
            counts["baseline"] += 1
            continue
        kind = "grew" if prev and prev["status"] != "baseline" else "new"
        text = format_event(conn, ev, labels, kind, prev, cfg, side)
        status, err = _deliver(send, text, log)
        _record(conn, kind, status, text, err, ev, labels, side)
        if status == "failed":
            counts["failed"] += 1
            continue
        with conn:
            conn.execute(
                f"UPDATE {side.events} SET alert_state='alerted', last_alerted_at=? WHERE id=?",
                (store.now(), ev["id"]),
            )
        counts[kind] += 1
    return counts


# ---------------------------------------------------------------- health


def _hours_since(ts: str | None, now: datetime) -> float | None:
    return None if not ts else (now - _ts(ts)).total_seconds() / 3600


def health_problems(
    conn, cfg: dict, now: datetime, run: dict | None = None
) -> list[tuple[str, str]]:
    """(key, text) per problem: no successful poll for hours while polls were due, a run's parse
    failure rate above the limit, a failed run, or unrecovered reconciliation misses."""
    a = cfg["alerts"]
    out = []
    last_ok = conn.execute(
        "SELECT MAX(finished_at) FROM runs WHERE job = 'poll' AND status = 'ok'"
    ).fetchone()[0]
    any_poll = conn.execute("SELECT 1 FROM runs WHERE job = 'poll' LIMIT 1").fetchone()
    et = now.astimezone(ET_ZONE)
    due = et.weekday() < 5 and et.hour >= 6 + a["health_no_poll_hours"]
    age = _hours_since(last_ok, now)
    if any_poll and due and (age is None or age > a["health_no_poll_hours"]):
        out.append(
            ("no_poll", f"No successful poll for {'ever' if age is None else f'{age:.1f} hours'}.")
        )
    if run:
        c = run.get("counts", {})
        tried = c.get("parsed", 0) + c.get("parse_failed", 0)
        if c.get("parse_failed") and c["parse_failed"] / tried > a["health_max_parse_failure_rate"]:
            out.append(("parse_failures", (f"{run['job']}: {c['parse_failed']} of {tried} filings "
                        f"failed to parse ({c['parse_failed'] / tried:.1%}).")))  # fmt: skip
        if run.get("status") not in (None, "ok"):
            out.append((f"run_{run['job']}", (f"{run['job']} ended '{run['status']}': "
                        f"{(run.get('error') or '')[:300]}")))  # fmt: skip
    recent = (now - timedelta(days=cfg["live"]["reconcile_lookback_days"])).date().isoformat()
    bad = conn.execute(
        """SELECT day, status FROM reconciliation WHERE status != 'ok' AND day >= ?
           ORDER BY day DESC LIMIT 5""",
        (recent,),
    ).fetchall()
    if bad:
        out.append(("reconcile", "Unrecovered filings: "
                    + ", ".join(f"{r['day']} ({r['status']})" for r in bad)))  # fmt: skip
    return out


def send_health(conn, cfg: dict, send: Sender, now: datetime | None = None, run: dict | None = None,
                log=None) -> list[str]:  # fmt: skip
    """Send each problem, at most once per `health_repeat_hours`. Returns the keys sent."""
    now = now or datetime.now(UTC)
    sent = []
    for key, text in health_problems(conn, cfg, now, run):
        mk = f"health_last_{key}"
        age = _hours_since(store.get_meta(conn, mk), now)
        if age is not None and age < cfg["alerts"]["health_repeat_hours"]:
            continue
        msg = f"⚠️ <b>Insider Radar health</b>\n{html.escape(text)}"
        status, err = _deliver(send, msg, log)
        _record(conn, "health", status, msg, err)
        if status != "failed":
            with conn:
                store.set_meta(conn, mk, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
            sent.append(key)
    return sent


# ---------------------------------------------------------------- digest


def _digest_key(side: Side) -> str:
    return "sell_digest_last_date" if side is SELL else "digest_last_date"


def digest_due(conn, cfg: dict, now: datetime, side: Side = BUY) -> str | None:
    """The local date to send a digest for, or None if not due yet or already sent."""
    a = cfg["alerts"]
    local = now.astimezone(ZoneInfo(a["digest_timezone"]))
    if local.hour < a["digest_hour"]:
        return None
    day = local.date().isoformat()
    return None if store.get_meta(conn, _digest_key(side)) == day else day


def _short_money(x: float | None) -> str:
    """At most 6 characters, for table columns: $771k, $2.3M, $18.7M, $625M, $1.2B."""
    if x is None:
        return "?"
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= div:
            v = x / div
            return f"${v:.1f}{unit}" if v < 100 and unit != "k" else f"${v:.0f}{unit}"
    return f"${x:.0f}"


def _row(first: str, ticker, labels, n_ins, total, score, last) -> list[str]:
    lab = "+".join(LABELS[x][0] for x in labels)  # C, L, C+L; sells: C (conviction), B (big)
    when = f"{datetime.fromisoformat(last):%m/%d}" if last else ""
    return [first, (ticker or "?")[:5], lab, str(n_ins), _short_money(total),
            f"{score:.1f}" if score is not None else "", when]  # fmt: skip


TABLE_HEAD = ["#", "Tick", "Typ", "Ins", "Total", "Score", "Last"]
TABLE_RIGHT = {0, 3, 4, 5}  # right-aligned columns


def _table(rows: list[list[str]]) -> str:
    """A monospace table (Telegram <pre>), about 35 characters wide to fit a phone screen."""
    rows = [TABLE_HEAD, *rows]
    keep = [i for i in range(len(TABLE_HEAD)) if any(r[i] for r in rows[1:])]
    width = {i: max(len(r[i]) for r in rows) for i in keep}
    out = [" ".join(r[i].rjust(width[i]) if i in TABLE_RIGHT else r[i].ljust(width[i])
                    for i in keep).rstrip() for r in rows]  # fmt: skip
    return "<pre>" + html.escape("\n".join(out)) + "</pre>"


def build_digest(conn, cfg: dict, now: datetime, side: Side = BUY) -> str:
    """The daily digest. Buys: alerts, top active buy events and health. Sells (sent by the
    sell bot): sell alerts and top active sell events; health stays in the buy digest."""
    a = cfg["alerts"]
    sell = side is SELL
    since = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    local = now.astimezone(ZoneInfo(a["digest_timezone"]))
    title = "Insider Radar sells digest" if sell else "Insider Radar digest"
    lines = [f"{'🔻' if sell else '🗞'} <b>{title}, {local:%a %b} {local.day}</b>"]
    new = conn.execute(
        """SELECT a.kind, a.labels, COALESCE(i.ticker, (SELECT t.ticker_at_filing FROM transactions t
           WHERE t.issuer_cik = a.issuer_cik ORDER BY t.available_at DESC LIMIT 1)) AS ticker, i.name, a.issuer_cik, a.n_insiders, a.total_value
           FROM alerts a LEFT JOIN issuers i ON i.cik = a.issuer_cik
           WHERE a.kind IN ('new', 'grew') AND a.status IN ('sent', 'dry_run')
           AND a.created_at >= ? AND a.side = ? ORDER BY a.id""",
        (since, side.name),
    ).fetchall()
    lines.append(f"\n<b>Alerts in the last 24 hours: {len(new)}</b>")
    if new:
        body = [_row(r["kind"], r["ticker"], json.loads(r["labels"] or "[]"), r["n_insiders"],
                     r["total_value"], None, None) for r in new]  # fmt: skip
        lines.append(_table(body))
    active_days = cfg[side.event_cfg]["active_days"]
    active_from = (now - timedelta(days=active_days)).date().isoformat()
    rows = conn.execute(
        f"""SELECT e.*, COALESCE(i.ticker, (SELECT t.ticker_at_filing FROM transactions t
           WHERE t.issuer_cik = e.issuer_cik ORDER BY t.available_at DESC LIMIT 1)) AS ticker, i.name FROM {side.events} e LEFT JOIN issuers i ON i.cik = e.issuer_cik
           WHERE e.window_end >= ? AND COALESCE(e.alert_state, '') != 'superseded'
           ORDER BY e.score DESC""",
        (active_from,),
    ).fetchall()
    top = [r for r in rows if event_labels(r, cfg, side) and not excluded(r, cfg, side)]
    top = top[: a["digest_top"]]
    lines.append(f"\n<b>Top {len(top)} active (a {side.noun} in the last {active_days} days)</b>")
    if top:
        body = [_row(str(n), r["ticker"], event_labels(r, cfg, side), r["n_insiders"],
                     r["total_value"], r["score"], r["window_end"])
                for n, r in enumerate(top, 1)]  # fmt: skip
        lines.append(_table(body))
    if sell:
        sa = cfg["sell_alerts"]
        lines.append(
            f"C = Conviction sell ({sa['conviction_min_insiders']}+ insiders, "
            f"{sa['conviction_min_holdings_sold']:.0%}+ of holdings sold), B = Big sell "
            f"({_short_money(sa['big_min_total_usd'])}+, 1-{sa['big_max_insiders']} insiders). "
            "Last = latest sale."
        )
        lines.append("\n<i>Informational only, not investment advice. In backtests (2016–2026) "
                     "these sales did not predict lower returns.</i>")  # fmt: skip
        return "\n".join(lines)
    lines.append("C = Cluster buy (3+ insiders), L = Large buy ($5M+). Last = latest buy.")
    polls = conn.execute(
        """SELECT status, counts FROM runs WHERE job = 'poll' AND started_at >= ?""", (since,)
    ).fetchall()
    ok = sum(r["status"] == "ok" for r in polls)
    fetched = failed = 0
    for r in polls:
        c = json.loads(r["counts"] or "{}")
        fetched += c.get("fetched", 0)
        failed += c.get("parse_failed", 0) + c.get("fetch_failed", 0)
    last_ok = conn.execute(
        "SELECT MAX(finished_at) FROM runs WHERE job = 'poll' AND status = 'ok'"
    ).fetchone()[0]
    rec = conn.execute(
        "SELECT day, index_count, missing_fetched, status FROM reconciliation ORDER BY day DESC LIMIT 1"
    ).fetchone()
    lines.append("\n<b>Health</b>")
    lines.append(f"Polls (24h): {ok} ok of {len(polls)}; {fetched} filings fetched, {failed} failed. "
                 f"Last ok poll: {last_ok or 'never'}.")  # fmt: skip
    if rec:
        lines.append(f"Reconciled {rec['day']}: {rec['index_count']} filings in the index, "
                     f"{rec['missing_fetched']} missed by the poller and fetched, {rec['status']}.")  # fmt: skip
    lines.append("\n<i>Informational only, not investment advice.</i>")
    return "\n".join(lines)


def send_digest(conn, cfg: dict, send: Sender, now: datetime | None = None, force=False,
                log=None, side: Side = BUY) -> str | None:  # fmt: skip
    """Send today's digest if due (or forced). Returns its status, or None if not due."""
    now = now or datetime.now(UTC)
    day = digest_due(conn, cfg, now, side)
    if day is None and not force:
        return None
    text = build_digest(conn, cfg, now, side)
    status, err = _deliver(send, text, log)
    _record(conn, "digest", status, text, err, side=side)
    if status != "failed" and day:
        with conn:
            store.set_meta(conn, _digest_key(side), day)
    return status


def strip_tags(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))
