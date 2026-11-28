"""Retry a failed request through a new proxy, with backoff.

The loop is the same for every proxy source in ``rotation.py``:

1. take a proxy from the source
2. send the request
3. on a connection error, a timeout, or a 429/5xx status: tell the source it
   failed (a pool counts the failure, a sticky session switches to a new
   session ID), wait, and try again

A 407 from the proxy stops at once: the username or password is wrong, and a
new IP won't change that.

``with_retry`` retries any call that takes a proxy URL, so a multi-step flow on
a sticky session can be retried as a whole (``examples/sticky_country_session.py``).
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Awaitable, Callable, Mapping, Optional, TypeVar
from urllib.parse import urlsplit

import requests

from rotation import ProxySource

T = TypeVar("T")

# Rate limits and server or gateway errors. Anything else is returned to the caller.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

OnRetry = Callable[[int, str, str, float], None]


class RetryableError(Exception):
    """A failure that a new proxy (and a short wait) may fix."""

    def __init__(self, reason: str, retry_after: Optional[float] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


class ProxyAuthError(RuntimeError):
    """The proxy answered 407: check the username and password."""


class RetriesExhausted(RuntimeError):
    """Every attempt failed. ``last_error`` holds the last failure.

    Failure reasons are short (``HTTP 503``, ``ProxyError``, ``ReadTimeout``);
    the client's own exception is chained as ``last_error.__cause__``.
    """

    def __init__(self, attempts: int, last_error: RetryableError) -> None:
        super().__init__(f"gave up after {attempts} attempts; last error: {last_error.reason}")
        self.attempts = attempts
        self.last_error = last_error


def proxy_label(proxy_url: str) -> str:
    """host:port of a proxy URL, for log lines (no credentials)."""
    parts = urlsplit(proxy_url)
    return f"{parts.hostname}:{parts.port}" if parts.port else str(parts.hostname)


def backoff_delay(
    attempt: int, *, base: float = 1.0, cap: float = 30.0, rng: Optional[random.Random] = None
) -> float:
    """Seconds to wait after failed attempt number ``attempt`` (1, 2, 3, ...).

    The ceiling doubles with each attempt (1s, 2s, 4s, ...) up to ``cap``. The
    wait is a random point in the upper half of that ceiling, so parallel
    workers don't all retry at the same moment.
    """
    ceiling = min(cap, base * 2 ** (attempt - 1))
    rng = rng or random
    return ceiling / 2 + rng.random() * ceiling / 2


def retry_after_seconds(headers: Mapping[str, str]) -> Optional[float]:
    """The Retry-After header in seconds, if it's a number. HTTP dates are ignored."""
    value = headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        return None


def check_status(status: int, headers: Mapping[str, str]) -> None:
    """Raise ProxyAuthError for 407 and RetryableError for 429/5xx."""
    if status == 407:
        raise ProxyAuthError("the proxy answered 407: check the username and password")
    if status in RETRY_STATUSES:
        raise RetryableError(f"HTTP {status}", retry_after_seconds(headers))


def _wait_for(attempt: int, error: RetryableError, base: float, cap: float, rng) -> float:
    wait = backoff_delay(attempt, base=base, cap=cap, rng=rng)
    if error.retry_after is not None:
        wait = max(wait, error.retry_after)
    return wait


def with_retry(
    call: Callable[[str], T],
    source: ProxySource,
    *,
    attempts: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    rng: Optional[random.Random] = None,
    on_retry: Optional[OnRetry] = None,
) -> T:
    """Run ``call(proxy_url)``, taking a new proxy from ``source`` after each failure.

    ``call`` signals a failure worth retrying by raising ``RetryableError``.
    ``on_retry(attempt, proxy_url, reason, wait)`` is called before each wait.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(1, attempts + 1):
        proxy = source.get()
        try:
            result = call(proxy)
        except RetryableError as error:
            source.failed(proxy)
            if attempt == attempts:
                raise RetriesExhausted(attempts, error) from error
            wait = _wait_for(attempt, error, base_delay, max_delay, rng)
            if on_retry:
                on_retry(attempt, proxy, error.reason, wait)
            sleep(wait)
        else:
            source.succeeded(proxy)
            return result
    raise AssertionError("unreachable")


# --- Requests (sync) -------------------------------------------------------


def request_once(
    url: str,
    proxy_url: str,
    *,
    timeout: float = 30,
    session: Optional[requests.Session] = None,
    **kwargs,
) -> requests.Response:
    """One GET through ``proxy_url``. Raises RetryableError or ProxyAuthError on failure.

    Without ``session`` each call opens a new connection. Pass a
    ``requests.Session`` to keep cookies across the steps of a flow.
    """
    proxies = {"http": proxy_url, "https": proxy_url}
    get = session.get if session is not None else requests.get
    try:
        response = get(url, proxies=proxies, timeout=timeout, **kwargs)
    except requests.exceptions.ProxyError as exc:
        # For HTTPS targets a 407 arrives as a failed CONNECT tunnel.
        if "407" in str(exc):
            raise ProxyAuthError("the proxy answered 407: check the username and password") from exc
        raise RetryableError(type(exc).__name__) from exc
    except (
        requests.ConnectionError,
        requests.Timeout,
        requests.exceptions.ChunkedEncodingError,
    ) as exc:
        raise RetryableError(type(exc).__name__) from exc
    check_status(response.status_code, response.headers)
    return response


def fetch_with_retry(
    url: str,
    source: ProxySource,
    *,
    timeout: float = 30,
    session: Optional[requests.Session] = None,
    **retry_options,
) -> requests.Response:
    """GET ``url``, retrying through a new proxy from ``source`` after a failure."""
    return with_retry(
        lambda proxy: request_once(url, proxy, timeout=timeout, session=session),
        source,
        **retry_options,
    )


# --- aiohttp (async) -------------------------------------------------------


async def with_retry_async(
    call: Callable[[str], Awaitable[T]],
    source: ProxySource,
    *,
    attempts: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: Optional[random.Random] = None,
    on_retry: Optional[OnRetry] = None,
) -> T:
    """The async twin of ``with_retry``: ``call`` is a coroutine function."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(1, attempts + 1):
        proxy = source.get()
        try:
            result = await call(proxy)
        except RetryableError as error:
            source.failed(proxy)
            if attempt == attempts:
                raise RetriesExhausted(attempts, error) from error
            wait = _wait_for(attempt, error, base_delay, max_delay, rng)
            if on_retry:
                on_retry(attempt, proxy, error.reason, wait)
            await sleep(wait)
        else:
            source.succeeded(proxy)
            return result
    raise AssertionError("unreachable")


async def request_once_async(session, url: str, proxy_url: str) -> str:
    """One GET through ``proxy_url`` with an ``aiohttp.ClientSession``; returns the body.

    Raises RetryableError or ProxyAuthError on failure.
    """
    import aiohttp

    try:
        async with session.get(url, proxy=proxy_url) as response:
            check_status(response.status, response.headers)
            return await response.text()
    except aiohttp.ClientHttpProxyError as exc:
        # For HTTPS targets the proxy's answer to CONNECT lands here.
        if exc.status == 407:
            raise ProxyAuthError("the proxy answered 407: check the username and password") from exc
        raise RetryableError(f"proxy answered {exc.status} to CONNECT") from exc
    except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as exc:
        raise RetryableError(type(exc).__name__) from exc


async def fetch_with_retry_async(session, url: str, source: ProxySource, **retry_options) -> str:
    """GET ``url`` with aiohttp, retrying through a new proxy from ``source`` after a failure."""
    return await with_retry_async(
        lambda proxy: request_once_async(session, url, proxy), source, **retry_options
    )
