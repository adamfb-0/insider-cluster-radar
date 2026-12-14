"""M3 alerts: labels, never twice, grew, baselines, health, digest, Telegram. Synthetic, no network."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from radar import alerts, store
from radar.events import run_detection

from .test_events import add, line, owner

NOW = datetime(2026, 11, 12, 15, 0, tzinfo=UTC)  # Thursday 10:00 ET


class Outbox:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def __call__(self, text):
        if self.fail:
            raise alerts.AlertError("Telegram HTTP 502")
        self.sent.append(text)


def buy(conn, cik, day, value, accepted=None, price=50.37, **kw):
    add(conn, [owner(cik, **kw)], [line(day, shares=value / price, price=price)],
        accepted=accepted or f"{day}T21:00:00Z")  # fmt: skip


def detect(conn, cfg):
    run_detection(conn, cfg)


def kinds(conn):
    return [(r["kind"], r["status"], json.loads(r["labels"] or "null"), r["n_insiders"])
            for r in conn.execute("SELECT * FROM alerts WHERE kind != 'health' ORDER BY id")]  # fmt: skip


@pytest.fixture
def started(conn):
    store.set_meta(conn, "alerts_started_at", "2026-11-01T00:00:00Z")
    conn.commit()


def test_cluster_alert_once_then_grew(conn, cfg, started):
    for i, d in enumerate(("2026-11-09", "2026-11-10", "2026-11-11")):
        buy(conn, 10 + i, d, 60_000, officer=i == 0, title="CEO" if i == 0 else None)
    detect(conn, cfg)
    out = Outbox()
    assert alerts.process_events(conn, cfg, out, NOW)["new"] == 1
    assert "New: Cluster buy" in out.sent[0] and "3 insiders bought $180k" in out.sent[0]
    assert "CEO Owner 10" in out.sent[0] and "Acme Corp (ACME)" in out.sent[0]
    assert "sec.gov/Archives/edgar/data/100/" in out.sent[0]
    assert alerts.process_events(conn, cfg, out, NOW)["new"] == 0  # never twice
    detect(conn, cfg)
    assert alerts.process_events(conn, cfg, out, NOW) == {
        "new": 0, "grew": 0, "baseline": 0, "failed": 0, "excluded": 0}  # fmt: skip
    buy(conn, 13, "2026-11-12", 60_000, accepted="2026-11-12T14:00:00Z")
    detect(conn, cfg)
    assert alerts.process_events(conn, cfg, out, NOW)["grew"] == 1
    assert "Grew: Cluster buy" in out.sent[1] and "now 4 insiders (was 3)" in out.sent[1]
    assert len(out.sent) == 2
    assert [k[:2] for k in kinds(conn)] == [("new", "sent"), ("grew", "sent")]


def test_large_label_and_gaining_a_label(conn, cfg, started):
    buy(conn, 10, "2026-11-10", 3_000_000)
    buy(conn, 11, "2026-11-11", 2_500_000)  # $5.5M with 2 insiders: Large buy only
    detect(conn, cfg)
    out = Outbox()
    alerts.process_events(conn, cfg, out, NOW)
    assert out.sent[0].startswith("🟢 <b>New: Large buy</b>")
    buy(conn, 12, "2026-11-12", 50_000, accepted="2026-11-12T14:00:00Z")
    detect(conn, cfg)
    alerts.process_events(conn, cfg, out, NOW)
    assert "Grew: Cluster buy + Large buy" in out.sent[1] and "now Cluster buy" in out.sent[1]


def test_small_and_flagged_events_are_not_alerted(conn, cfg, started):
    buy(conn, 10, "2026-11-10", 200_000)  # 1 insider, $200k: an event, but no label
    for i, d in enumerate(("2026-11-09", "2026-11-10", "2026-11-11")):  # sub-dollar cluster
        add(conn, [owner(20 + i)], [line(d, shares=200_000, price=0.5)], issuer=200, ticker="PENY",
            accepted=f"{d}T21:00:00Z")  # fmt: skip
    detect(conn, cfg)
    out = Outbox()
    c = alerts.process_events(conn, cfg, out, NOW)
    assert out.sent == [] and c["excluded"] == 1


def test_baselines_first_run_and_old_events(conn, cfg):
    for i, d in enumerate(("2026-10-01", "2026-10-02", "2026-10-05")):
        buy(conn, 10 + i, d, 60_000)
    detect(conn, cfg)
    out = Outbox()
    # first run: alerts start now; the existing event gets a silent baseline
    assert alerts.process_events(conn, cfg, out, NOW)["baseline"] == 1 and out.sent == []
    assert store.get_meta(conn, "alerts_started_at") == "2026-11-12T15:00:00Z"
    assert alerts.process_events(conn, cfg, out, NOW)["baseline"] == 0
    # a 4th insider after the start: news, sent as "new" (nothing was sent before)
    buy(conn, 13, "2026-10-20", 60_000, accepted="2026-11-12T15:30:00Z")
    detect(conn, cfg)
    alerts.process_events(conn, cfg, out, NOW + timedelta(hours=1))
    assert "New: Cluster buy" in out.sent[0] and "4 insiders" in out.sent[0]


def test_stale_event_beyond_max_age_is_baselined(conn, cfg, started):
    for i, d in enumerate(("2026-11-02", "2026-11-03", "2026-11-04")):
        buy(conn, 10 + i, d, 60_000)  # newest filing 2026-11-04: older than 72 h at NOW
    detect(conn, cfg)
    out = Outbox()
    assert alerts.process_events(conn, cfg, out, NOW)["baseline"] == 1 and out.sent == []


def test_failed_send_is_retried(conn, cfg, started):
    for i, d in enumerate(("2026-11-09", "2026-11-10", "2026-11-11")):
        buy(conn, 10 + i, d, 60_000)
    detect(conn, cfg)
    assert alerts.process_events(conn, cfg, Outbox(fail=True), NOW)["failed"] == 1
    out = Outbox()
    assert alerts.process_events(conn, cfg, out, NOW)["new"] == 1 and len(out.sent) == 1
    assert [k[:2] for k in kinds(conn)] == [("new", "failed"), ("new", "sent")]


def test_dry_run_counts_as_handled(conn, cfg, started):
    for i, d in enumerate(("2026-11-09", "2026-11-10", "2026-11-11")):
        buy(conn, 10 + i, d, 60_000)
    detect(conn, cfg)
    logged = []
    assert alerts.process_events(conn, cfg, None, NOW, log=logged.append)["new"] == 1
    assert "dry run" in logged[0]
    assert alerts.process_events(conn, cfg, None, NOW)["new"] == 0


def test_window_shift_keeps_alert_state(conn, cfg, started):
    for i, d in enumerate(("2026-11-09", "2026-11-10", "2026-11-11")):
        buy(conn, 10 + i, d, 60_000)
    detect(conn, cfg)
    out = Outbox()
    alerts.process_events(conn, cfg, out, NOW)
    # a late filing with an earlier buy moves window_start: a new event row
    buy(conn, 13, "2026-11-05", 60_000, accepted="2026-11-12T14:00:00Z")
    detect(conn, cfg)
    rows = conn.execute("SELECT window_start, alert_state FROM buy_events ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("2026-11-09", "alerted"), ("2026-11-05", None)]
    alerts.process_events(conn, cfg, out, NOW)
    assert len(out.sent) == 2 and "Grew" in out.sent[1] and "was 3" in out.sent[1]
    states = [r[0] for r in conn.execute("SELECT alert_state FROM buy_events ORDER BY id")]
    assert states == ["superseded", "alerted"]
    alerts.process_events(conn, cfg, out, NOW)
    assert len(out.sent) == 2


def run_row(conn, job, status, finished):
    conn.execute("INSERT INTO runs(job, started_at, finished_at, status, counts) VALUES (?,?,?,?,?)",
                 (job, finished, finished, status, json.dumps({"fetched": 5})))  # fmt: skip
    conn.commit()


def test_health_problems_and_repeat_limit(conn, cfg):
    now = NOW + timedelta(hours=8)  # Thursday 18:00 ET: polls were due
    assert alerts.health_problems(conn, cfg, now) == []  # no poll ever ran yet
    run_row(conn, "poll", "ok", "2026-11-12T14:00:00Z")
    assert [k for k, _ in alerts.health_problems(conn, cfg, now)] == ["no_poll"]
    sat = datetime(2026, 11, 14, 20, 0, tzinfo=UTC)
    assert alerts.health_problems(conn, cfg, sat) == []  # weekend: no polls expected
    run = {"job": "poll", "status": "blocked", "error": "3 consecutive 403s",
           "counts": {"parsed": 90, "parse_failed": 10}}  # fmt: skip
    keys = [k for k, _ in alerts.health_problems(conn, cfg, now, run)]
    assert keys == ["no_poll", "parse_failures", "run_poll"]
    out = Outbox()
    assert alerts.send_health(conn, cfg, out, now, run) == keys
    assert alerts.send_health(conn, cfg, out, now + timedelta(hours=1), run) == []
    # 7 hours later it is 01:00 ET: no poll is due, the run's own problems are sent again
    assert alerts.send_health(conn, cfg, out, now + timedelta(hours=7), run) == keys[1:]
    assert "10 of 100 filings failed to parse (10.0%)" in out.sent[1]


def test_unrecovered_reconciliation_is_a_problem(conn, cfg):
    conn.execute("INSERT INTO reconciliation VALUES ('2026-11-10', 900, 899, 0, 'unrecovered 1')")
    conn.execute("INSERT INTO reconciliation VALUES ('2026-09-01', 900, 899, 0, 'unrecovered 1')")
    (p,) = alerts.health_problems(conn, cfg, NOW)
    assert p[0] == "reconcile" and "2026-11-10" in p[1] and "2026-09-01" not in p[1]


def test_digest_once_per_stockholm_day(conn, cfg, started):
    for i, d in enumerate(("2026-11-09", "2026-11-10", "2026-11-11")):
        buy(conn, 10 + i, d, 60_000)
    detect(conn, cfg)
    alerts.process_events(conn, cfg, Outbox(), NOW)
    run_row(conn, "poll", "ok", "2026-11-12T14:50:00Z")
    conn.execute("INSERT INTO reconciliation VALUES ('2026-11-11', 950, 948, 2, 'ok')")
    early = datetime(2026, 11, 13, 5, 30, tzinfo=UTC)  # 06:30 Stockholm (winter, UTC+1)
    assert alerts.digest_due(conn, cfg, early) is None
    at7 = datetime(2026, 11, 13, 6, 5, tzinfo=UTC)
    out = Outbox()
    assert alerts.send_digest(conn, cfg, out, at7) == "sent"
    d = out.sent[-1]
    assert "Top 1 active" in d and "ACME" in d and "Cluster" in d
    table = d.split("<pre>")[2].split("</pre>")[0]  # [1] is the 24-hour alerts table
    assert table.splitlines() == ["# Tick Typ Ins Total Score Last",
                                  "1 ACME C     3 $180k   2.9 11/11"]  # fmt: skip
    assert "Reconciled 2026-11-11: 950 filings in the index, 2 missed by the poller" in d
    assert alerts.send_digest(conn, cfg, out, at7 + timedelta(hours=1)) is None
    assert alerts.send_digest(conn, cfg, out, at7 + timedelta(hours=1), force=True) == "sent"


def test_telegram_errors_hide_the_token():
    def handler(req):
        assert req.url.path == "/botSECRET123/sendMessage"
        assert json.loads(req.content)["parse_mode"] == "HTML"
        return httpx.Response(401, text='{"ok":false,"description":"Unauthorized"}')

    tg = alerts.Telegram("SECRET123", "42", transport=httpx.MockTransport(handler))
    with pytest.raises(alerts.AlertError) as e:
        tg.send("hi")
    assert "SECRET123" not in str(e.value) and "401" in str(e.value)

    def boom(req):
        raise httpx.ConnectError("failed for https://api.telegram.org/botSECRET123/sendMessage")

    tg = alerts.Telegram("SECRET123", "42", transport=httpx.MockTransport(boom))
    with pytest.raises(alerts.AlertError) as e:
        tg.send("hi")
    assert "SECRET123" not in str(e.value)
