"""Alpaca client and probe helpers. No network: httpx.MockTransport, synthetic responses
(shaped like Alpaca's documented bars response; replace with a real fixture after the probe)."""

from datetime import date

import httpx
import pytest

from radar.alpaca_prices import (
    AlpacaAuthError,
    AlpacaClient,
    AlpacaError,
    bar_date,
    compare_closes,
    default_end,
    parse_bars,
    probe_asof,
)
from radar.manual_prices import TickerContext


def make(handler, **kw):
    sleeps = []
    t = [0.0]

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    c = AlpacaClient(
        key_id="kid", secret="sec", transport=httpx.MockTransport(handler),
        sleep=sleep, clock=lambda: t[0], **kw,
    )  # fmt: skip
    return c, sleeps


def bar(t, c):
    return {"t": t, "o": c, "h": c, "l": c, "c": c, "v": 100, "n": 1, "vw": c}


def test_keys_required(monkeypatch):
    monkeypatch.delenv("ALPACA_KEY_ID", raising=False)
    monkeypatch.delenv("ALPACA_SECRET", raising=False)
    with pytest.raises(AlpacaAuthError):
        AlpacaClient()


def test_request_params_headers_and_pagination(cfg):
    seen = []

    def h(req):
        seen.append(req)
        if "page_token" not in req.url.params:
            return httpx.Response(200, json={
                "bars": [bar("2024-01-02T05:00:00Z", 10.0), bar("2024-01-03T05:00:00Z", 11.0)],
                "symbol": "ACME", "next_page_token": "abc"})  # fmt: skip
        return httpx.Response(200, json={
            "bars": [bar("2024-07-01T04:00:00Z", 12.5)], "symbol": "ACME",
            "next_page_token": None})  # fmt: skip

    c, _ = make(h, requests_per_minute=6000)
    b = c.daily_bars("ACME", cfg, asof="2022-06-01", end="2024-12-31")
    assert b.rows == [("2024-01-02", 10.0), ("2024-01-03", 11.0), ("2024-07-01", 12.5)]
    assert b.requests == 2 and len(b.pages) == 2
    q = seen[0].url.params
    assert seen[0].url.path == "/v2/stocks/ACME/bars"
    assert (q["timeframe"], q["start"], q["end"]) == ("1Day", "2016-01-01", "2024-12-31")
    assert (q["adjustment"], q["feed"], q["asof"]) == ("split", "sip", "2022-06-01")
    assert seen[0].headers["APCA-API-KEY-ID"] == "kid"
    assert seen[0].headers["APCA-API-SECRET-KEY"] == "sec"
    assert seen[1].url.params["page_token"] == "abc"


def test_no_asof_param_by_default(cfg):
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"bars": None, "symbol": "X", "next_page_token": None})

    c, _ = make(h, requests_per_minute=6000)
    b = c.daily_bars("X", cfg)
    assert b.rows == [] and b.first_date is None
    assert "asof" not in seen[0].url.params


def test_rate_limit_spacing():
    c, sleeps = make(lambda req: httpx.Response(200, json={}), requests_per_minute=120)
    for _ in range(3):
        c.get_json("/x", {})
    assert sleeps == pytest.approx([0.5, 0.5])


def test_retries_429_and_5xx():
    codes = iter([429, 503, 200])
    c, sleeps = make(
        lambda req: httpx.Response(next(codes), json={"ok": 1}), requests_per_minute=6000
    )
    assert c.get_json("/x", {}) == {"ok": 1}
    assert c.requests == 3 and 1 in sleeps and 2 in sleeps


def test_gives_up_after_max_retries():
    c, _ = make(lambda req: httpx.Response(500), max_retries=2, requests_per_minute=6000)
    with pytest.raises(AlpacaError):
        c.get_json("/x", {})


@pytest.mark.parametrize("code", [401, 403])
def test_auth_errors_stop_without_retry(code):
    c, _ = make(lambda req: httpx.Response(code, json={"message": "forbidden"}),
                requests_per_minute=6000)  # fmt: skip
    with pytest.raises(AlpacaAuthError, match="forbidden"):
        c.get_json("/x", {})
    assert c.requests == 1


def test_bar_date_is_eastern():
    assert bar_date("2024-01-02T05:00:00Z") == "2024-01-02"  # EST midnight
    assert bar_date("2024-07-01T04:00:00Z") == "2024-07-01"  # EDT midnight


def test_parse_bars_skips_nonpositive_close():
    data = {"bars": [bar("2024-01-02T05:00:00Z", 0), bar("2024-01-03T05:00:00Z", 3.5)]}
    assert parse_bars(data) == [("2024-01-03", 3.5)]


def test_default_end_is_yesterday():
    assert default_end(date(2026, 12, 7)) == "2026-12-06"


def test_compare_closes():
    api = [("2024-01-02", 10.0), ("2024-01-03", 10.5), ("2024-01-04", 11.0), ("2024-01-08", 9.0)]
    csv = [("2023-12-29", 9.9), ("2024-01-02", 10.0), ("2024-01-03", 10.0), ("2024-01-05", 1.0),
           ("2024-01-08", 9.0)]  # fmt: skip
    r = compare_closes(api, csv, tolerance=0.01)
    assert (r["overlap"], r["from"], r["to"]) == (3, "2024-01-02", "2024-01-08")
    assert r["only_api"] == ["2024-01-04"] and r["only_csv"] == ["2024-01-05"]
    assert [d for d, _ in r["mismatches"]] == ["2024-01-03"]
    assert r["worst"][0] == "2024-01-03" and r["worst"][1] == pytest.approx(0.05)


def test_compare_closes_no_overlap():
    r = compare_closes([], [("2024-01-02", 1.0)])
    assert r["overlap"] == 0 and r["worst"] is None


def test_probe_asof():
    ctx = TickerContext(
        overrides={},
        today={"ACME": {1}},
        past={"OLD": {2: ("2018-01-02", "2022-06-01")},
              "DUP": {3: ("2016-01-04", "2019-03-01"), 4: ("2021-01-04", "2024-07-08")}},
        issuers={},
    )  # fmt: skip
    assert probe_asof("ACME", ctx) == (None, "listed today")
    assert probe_asof("OLD", ctx)[0] == "2022-06-01"
    assert probe_asof("DUP", ctx)[0] == "2024-07-08"
    assert probe_asof("NONE", ctx) == (None, "not in the database")


def _fixture(name):
    import json
    from pathlib import Path

    return json.loads((Path(__file__).parent / "fixtures" / name).read_text())


def test_split_adjusted_bars_have_no_jump(cfg):
    """Synthetic bars in the API's response shape (no real market data is published)."""
    from radar.manual_prices import find_jumps

    rows = parse_bars(_fixture("alpaca_bars_synthetic_split__2024-06.json"))
    assert rows[0] == ("2024-06-04", 48.2)
    assert ("2024-06-10", 49.35) in rows  # split day, already on the post-split scale
    assert find_jumps(rows, cfg) == []


def test_acquired_stock_last_bars():
    data = _fixture("alpaca_bars_synthetic_acquired__2026-05.json")
    assert data["next_page_token"] is None and data["symbol"] == "ACQD"
    assert parse_bars(data)[-1] == ("2026-05-08", 7.5)
