"""M0 helper: polite, cached SEC fetcher for the Gate 0 probes.

Usage: uv run python scripts/m0_fetch.py URL [URL ...]
Prints the cache path for each URL. Not part of the radar package (M1 builds the real client).
"""

import hashlib
import os
import sys
import time
from pathlib import Path

import httpx

CACHE = Path(__file__).resolve().parent.parent / "scratch" / "m0_cache"
MIN_INTERVAL = 0.2  # 5 requests/second
_last = 0.0


def _user_agent() -> str:
    ua = os.environ.get("SEC_USER_AGENT")
    if not ua:
        env = Path(__file__).resolve().parent.parent / ".env"
        for line in env.read_text().splitlines():
            if line.startswith("SEC_USER_AGENT="):
                ua = line.split("=", 1)[1].strip().strip('"')
    if not ua:
        sys.exit("SEC_USER_AGENT not set")
    return ua


_client = httpx.Client(
    headers={"User-Agent": _user_agent(), "Accept-Encoding": "gzip, deflate"},
    timeout=30,
    follow_redirects=True,
)


def cache_path(url: str) -> Path:
    name = hashlib.sha256(url.encode()).hexdigest()[:20]
    return CACHE / name


def fetch(url: str, refresh: bool = False) -> bytes:
    global _last
    path = cache_path(url)
    if path.exists() and not refresh:
        return path.read_bytes()
    for attempt in range(5):
        wait = MIN_INTERVAL - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        r = _client.get(url)
        if r.status_code == 200:
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_bytes(r.content)
            (path.with_suffix(".url")).write_text(url)
            return r.content
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2**attempt)
            continue
        raise RuntimeError(f"{r.status_code} for {url}")
    raise RuntimeError(f"gave up on {url}")


if __name__ == "__main__":
    for u in sys.argv[1:]:
        fetch(u)
        print(cache_path(u), u)
