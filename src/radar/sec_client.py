"""HTTP client for sec.gov / data.sec.gov.

SEC rules (docs/sources.md): declare a User-Agent with name and email, stay at or below
5 requests/second (SEC limit is 10), back off on 429/5xx, stop after repeated 403s.
"""

import os
import time
from collections.abc import Callable

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}


class SecError(Exception):
    """A request failed after all retries."""


class SecForbidden(SecError):
    """A single 403. sec.gov also answers 403 for files that don't exist (M1 finding)."""


class SecBlocked(SecError):
    """Repeated 403s on consecutive requests: SEC is refusing us. Stop the run."""


class SecClient:
    def __init__(
        self,
        user_agent: str | None = None,
        requests_per_second: float = 5,
        max_retries: int = 5,
        max_consecutive_403: int = 3,
        timeout: float = 30,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        user_agent = user_agent or os.environ.get("SEC_USER_AGENT")
        if not user_agent or "@" not in user_agent:
            raise ValueError("SEC_USER_AGENT must be set to 'Name email@example.com'")
        self.min_interval = 1.0 / requests_per_second
        self.max_retries = max_retries
        self.max_403 = max_consecutive_403
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9
        self._consecutive_403 = 0
        self.requests = 0
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    @classmethod
    def from_config(cls, cfg: dict, **kw) -> "SecClient":
        s = cfg.get("sec", {})
        return cls(
            requests_per_second=s.get("requests_per_second", 5),
            max_retries=s.get("max_retries", 5),
            max_consecutive_403=s.get("max_consecutive_403", 3),
            timeout=s.get("timeout_seconds", 30),
            **kw,
        )

    def _throttle(self) -> None:
        wait = self.min_interval - (self._clock() - self._last)
        if wait > 0:
            self._sleep(wait)
        self._last = self._clock()

    def get(self, url: str) -> httpx.Response | None:
        """GET with rate limit and retries. Returns None on 404."""
        attempt = 0
        while True:
            self._throttle()
            self.requests += 1
            try:
                r = self._client.get(url)
            except httpx.TransportError as e:
                attempt += 1
                if attempt > self.max_retries:
                    raise SecError(f"{url}: {e!r}") from e
                self._sleep(2 ** (attempt - 1))
                continue
            if r.status_code == 200:
                self._consecutive_403 = 0
                return r
            if r.status_code == 404:
                self._consecutive_403 = 0
                return None
            if r.status_code == 403:
                self._consecutive_403 += 1
                if self._consecutive_403 >= self.max_403:
                    raise SecBlocked(f"{self._consecutive_403} consecutive 403s, last: {url}")
                self._sleep(2 * self._consecutive_403)
                raise SecForbidden(f"{url}: HTTP 403 (missing file or access refused)")
            if r.status_code in RETRY_STATUSES:
                attempt += 1
                if attempt > self.max_retries:
                    raise SecError(f"{url}: HTTP {r.status_code} after {self.max_retries} retries")
                retry_after = r.headers.get("Retry-After", "")
                delay = float(retry_after) if retry_after.isdigit() else 2 ** (attempt - 1)
                self._sleep(min(delay, 60))
                continue
            raise SecError(f"{url}: HTTP {r.status_code}")

    def get_bytes(self, url: str) -> bytes | None:
        r = self.get(url)
        return None if r is None else r.content

    def get_json(self, url: str):
        r = self.get(url)
        return None if r is None else r.json()

    def close(self) -> None:
        self._client.close()
