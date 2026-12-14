import httpx
import pytest

from radar.sec_client import SecBlocked, SecClient, SecError, SecForbidden


def make(handler, **kw):
    sleeps = []
    t = [0.0]

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    c = SecClient(
        user_agent="Test test@example.com",
        transport=httpx.MockTransport(handler),
        sleep=sleep,
        clock=lambda: t[0],
        **kw,
    )
    return c, sleeps


def test_user_agent_required(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(ValueError):
        SecClient()


def test_sends_user_agent_and_rate_limits():
    seen = []

    def h(req):
        seen.append(req.headers["User-Agent"])
        return httpx.Response(200, content=b"ok")

    c, sleeps = make(h, requests_per_second=5)
    for _ in range(3):
        assert c.get_bytes("https://www.sec.gov/x") == b"ok"
    assert seen == ["Test test@example.com"] * 3
    assert sleeps == pytest.approx([0.2, 0.2])  # no wait before the first request


def test_retries_429_then_succeeds():
    codes = iter([429, 503, 200])

    def h(req):
        return httpx.Response(next(codes), content=b"done")

    c, sleeps = make(h, requests_per_second=1000)
    assert c.get_bytes("https://www.sec.gov/x") == b"done"
    assert c.requests == 3
    assert 1 in sleeps and 2 in sleeps  # exponential backoff


def test_gives_up_after_max_retries():
    c, _ = make(lambda req: httpx.Response(500), max_retries=2, requests_per_second=1000)
    with pytest.raises(SecError):
        c.get("https://www.sec.gov/x")
    assert c.requests == 3


def test_404_returns_none():
    c, _ = make(lambda req: httpx.Response(404))
    assert c.get_bytes("https://www.sec.gov/missing") is None


def test_single_403_fails_only_that_url():
    codes = iter([403, 200])
    c, _ = make(lambda req: httpx.Response(next(codes)), requests_per_second=1000)
    with pytest.raises(SecForbidden):
        c.get("https://www.sec.gov/missing")
    assert c.get_bytes("https://www.sec.gov/x") == b""


def test_stops_after_repeated_403():
    c, _ = make(lambda req: httpx.Response(403), max_consecutive_403=3, requests_per_second=1000)
    for _ in range(2):
        with pytest.raises(SecForbidden):
            c.get("https://www.sec.gov/x")
    with pytest.raises(SecBlocked):
        c.get("https://www.sec.gov/x")
    assert c.requests == 3


def test_success_resets_403_count():
    codes = iter([403, 403, 200, 403, 403, 200])
    c, _ = make(lambda req: httpx.Response(next(codes)), requests_per_second=1000)
    for _ in range(2):
        for _ in range(2):
            with pytest.raises(SecForbidden):
                c.get("https://www.sec.gov/x")
        c.get("https://www.sec.gov/ok")
