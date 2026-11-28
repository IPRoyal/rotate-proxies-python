"""Retry logic: backoff, new session on failure, pool benching, and what isn't retried."""

import asyncio
import random

import pytest

from conftest import FakeAsyncSleep, FakeClock, FakeSleep
from retry import (
    ProxyAuthError,
    RetriesExhausted,
    RetryableError,
    backoff_delay,
    check_status,
    proxy_label,
    retry_after_seconds,
    with_retry,
    with_retry_async,
)
from rotation import ProxyPool, StickySession


def ids(*values):
    return iter(values).__next__


def sticky_source():
    return StickySession(
        lambda sid: f"http://u:p_session-{sid}_lifetime-10m@geo.iproyal.com:12321",
        ids("aaaa1111", "bbbb2222", "cccc3333", "dddd4444"),
    )


class FlakyCall:
    """Fails with the given errors in order, then returns 'ok'. Records the proxies."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.proxies = []

    def __call__(self, proxy):
        self.proxies.append(proxy)
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


# --- Backoff ---------------------------------------------------------------


def test_backoff_doubles_up_to_the_cap():
    class Top:
        def random(self):
            return 1.0

    waits = [backoff_delay(n, base=1, cap=10, rng=Top()) for n in range(1, 7)]
    assert waits == [1, 2, 4, 8, 10, 10]


def test_backoff_stays_in_the_upper_half_and_is_repeatable_with_a_seed():
    first = [backoff_delay(n, base=2, rng=random.Random(7)) for n in range(1, 5)]
    second = [backoff_delay(n, base=2, rng=random.Random(7)) for n in range(1, 5)]
    assert first == second
    for n, wait in enumerate(first, start=1):
        ceiling = 2 * 2 ** (n - 1)
        assert ceiling / 2 <= wait <= ceiling


@pytest.mark.parametrize(
    "headers, expected", [({"Retry-After": "5"}, 5.0), ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, None), ({}, None)]
)
def test_retry_after_seconds(headers, expected):
    assert retry_after_seconds(headers) == expected


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retry_statuses(status):
    with pytest.raises(RetryableError):
        check_status(status, {})


@pytest.mark.parametrize("status", [200, 301, 403, 404])
def test_other_statuses_go_back_to_the_caller(status):
    check_status(status, {})


def test_407_is_a_credentials_error():
    with pytest.raises(ProxyAuthError):
        check_status(407, {})


# --- Retry with a new session ----------------------------------------------


def test_sticky_retry_uses_a_new_session_for_each_attempt():
    sticky = sticky_source()
    call = FlakyCall(RetryableError("HTTP 503"), RetryableError("ConnectTimeout"))
    sleep = FakeSleep()
    assert with_retry(call, sticky, attempts=4, sleep=sleep, rng=random.Random(1)) == "ok"
    sessions = [p.split("_session-")[1][:8] for p in call.proxies]
    assert sessions == ["aaaa1111", "bbbb2222", "cccc3333"]
    assert len(sleep.waits) == 2
    assert 0.5 <= sleep.waits[0] <= 1 and 1 <= sleep.waits[1] <= 2


def test_on_retry_reports_each_failure():
    seen = []
    call = FlakyCall(RetryableError("HTTP 502"))
    with_retry(
        call,
        sticky_source(),
        sleep=FakeSleep(),
        on_retry=lambda attempt, proxy, reason, wait: seen.append((attempt, proxy_label(proxy), reason)),
    )
    assert seen == [(1, "geo.iproyal.com:12321", "HTTP 502")]


def test_retry_after_sets_the_minimum_wait():
    sleep = FakeSleep()
    call = FlakyCall(RetryableError("HTTP 429", retry_after=12))
    with_retry(call, sticky_source(), sleep=sleep, base_delay=1)
    assert sleep.waits == [12]


def test_gives_up_after_the_last_attempt():
    sleep = FakeSleep()
    call = FlakyCall(*[RetryableError(f"HTTP 503 #{n}") for n in range(5)])
    with pytest.raises(RetriesExhausted, match="after 3 attempts; last error: HTTP 503 #2"):
        with_retry(call, sticky_source(), attempts=3, sleep=sleep)
    assert len(call.proxies) == 3
    assert len(sleep.waits) == 2  # no wait after the last attempt


def test_auth_errors_and_other_exceptions_are_not_retried():
    for error in (ProxyAuthError("407"), ValueError("bad JSON")):
        sticky = sticky_source()
        call = FlakyCall(error)
        with pytest.raises(type(error)):
            with_retry(call, sticky, sleep=FakeSleep())
        assert len(call.proxies) == 1
        assert sticky.session_id == "aaaa1111"


def test_pool_retry_moves_to_the_next_proxy_and_benches_the_failing_one():
    proxies = ["http://u:p@10.0.0.1:8000", "http://u:p@10.0.0.2:8000"]
    pool = ProxyPool(proxies, max_failures=1, cooldown=60, clock=FakeClock())

    def call(proxy):
        if proxy == proxies[0]:
            raise RetryableError("ProxyError")
        return proxy

    assert with_retry(call, pool, sleep=FakeSleep()) == proxies[1]
    assert pool.benched() == [proxies[0]]
    # The next request goes straight to the healthy proxy.
    assert with_retry(call, pool, sleep=FakeSleep()) == proxies[1]


def test_async_retry_rotates_the_session_too():
    sticky = sticky_source()
    sleep = FakeAsyncSleep()
    proxies = []

    async def call(proxy):
        proxies.append(proxy)
        if len(proxies) < 3:
            raise RetryableError("HTTP 503")
        return "ok"

    assert asyncio.run(with_retry_async(call, sticky, sleep=sleep)) == "ok"
    assert [p.split("_session-")[1][:8] for p in proxies] == ["aaaa1111", "bbbb2222", "cccc3333"]
    assert len(sleep.waits) == 2


def test_attempts_must_be_positive():
    with pytest.raises(ValueError):
        with_retry(lambda p: "ok", sticky_source(), attempts=0)
