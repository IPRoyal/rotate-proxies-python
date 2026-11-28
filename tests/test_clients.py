"""Requests and aiohttp wired through the local mock proxy.

The mock proxy asks for credentials, records what each request carried, and
can fail on cue, so these tests run the real clients with no network access
and no proxy account.
"""

import asyncio
import json

import pytest

from conftest import TARGET_URL, FakeAsyncSleep, FakeClock, FakeSleep
from mock_proxy import MockProxy
from proxy_config import build_proxy_url
from retry import (
    ProxyAuthError,
    RetriesExhausted,
    fetch_with_retry,
    fetch_with_retry_async,
    request_once,
)
from rotation import GatewayRotating, ProxyPool, RoundRobin, StickySession

USERNAME = "user123"


def ids(*values):
    return iter(values).__next__


def local_sticky(proxy: MockProxy, *session_ids, country=None) -> StickySession:
    """A sticky session whose URLs point at the mock proxy instead of geo.iproyal.com."""
    return StickySession(
        lambda sid: build_proxy_url(
            USERNAME, "pass321", host="127.0.0.1", port=proxy.port,
            country=country, session=sid, lifetime="10m",
        ),
        ids(*session_ids),
    )


# --- Requests --------------------------------------------------------------


def test_sticky_password_reaches_the_proxy(mock_proxy):
    sticky = local_sticky(mock_proxy, "ab12CD34", country="us")
    echoed = request_once(TARGET_URL, sticky.get()).json()
    assert echoed["url"] == TARGET_URL
    assert echoed["username"] == USERNAME
    assert echoed["password"] == "pass321_country-us_session-ab12CD34_lifetime-10m"


def test_rotating_vs_sticky_example_wiring(mock_proxy):
    from rotating_vs_sticky import exit_ips

    rotating = GatewayRotating(build_proxy_url(USERNAME, "pass321", host="127.0.0.1", port=mock_proxy.port))
    sticky = local_sticky(mock_proxy, "aaaa1111")
    exit_ips(rotating, 3, url=TARGET_URL)
    exit_ips(sticky, 3, url=TARGET_URL)
    sessions = [record["session"] for record in mock_proxy.seen]
    assert sessions == [None, None, None, "aaaa1111", "aaaa1111", "aaaa1111"]
    # Without a requests.Session, each request opens its own connection.
    assert len({record["client_port"] for record in mock_proxy.seen}) == 6


def test_failed_sticky_request_retries_on_a_new_session():
    with MockProxy(fail_sessions={"aaaa1111"}) as proxy:
        sticky = local_sticky(proxy, "aaaa1111", "bbbb2222")
        sleep = FakeSleep()
        response = fetch_with_retry(TARGET_URL, sticky, sleep=sleep)
        assert response.json()["session"] == "bbbb2222"
        assert [(r["session"], r["status"]) for r in proxy.seen] == [
            ("aaaa1111", 503),
            ("bbbb2222", 200),
        ]
        assert len(sleep.waits) == 1


def test_429_with_retry_after_is_honoured():
    with MockProxy(fail_first=1, fail_status=429, retry_after="3") as proxy:
        source = GatewayRotating(proxy.url(USERNAME, "pass321"))
        sleep = FakeSleep()
        assert fetch_with_retry(TARGET_URL, source, sleep=sleep, base_delay=0.1).status_code == 200
        assert sleep.waits == [3.0]


def test_retries_run_out():
    with MockProxy(fail_first=10) as proxy:
        source = GatewayRotating(proxy.url(USERNAME, "pass321"))
        with pytest.raises(RetriesExhausted, match="HTTP 503"):
            fetch_with_retry(TARGET_URL, source, attempts=3, sleep=FakeSleep())
        assert len(proxy.seen) == 3


def test_pool_benches_a_dead_proxy_and_uses_the_next(mock_proxy, dead_proxy_url):
    good = mock_proxy.url(USERNAME, "pass321")
    pool = ProxyPool([dead_proxy_url, good], max_failures=1, cooldown=60, clock=FakeClock())
    response = fetch_with_retry(TARGET_URL, pool, timeout=5, sleep=FakeSleep())
    assert response.json()["username"] == USERNAME
    assert pool.benched() == [dead_proxy_url]


def test_wrong_password_is_not_retried_over_http():
    with MockProxy(password_prefix="right") as proxy:
        source = GatewayRotating(proxy.url(USERNAME, "wrong"))
        with pytest.raises(ProxyAuthError):
            fetch_with_retry(TARGET_URL, source, sleep=FakeSleep())


def test_wrong_password_is_not_retried_over_https():
    """For an HTTPS target the 407 comes back on the CONNECT request."""
    with MockProxy(password_prefix="right") as proxy:
        source = GatewayRotating(proxy.url(USERNAME, "wrong"))
        sleep = FakeSleep()
        with pytest.raises(ProxyAuthError):
            fetch_with_retry("https://example.test/ip", source, timeout=5, sleep=sleep)
        assert sleep.waits == []


def test_special_characters_survive_the_list_format(tmp_path, mock_proxy):
    from rotation import load_proxy_list

    path = tmp_path / "proxies.txt"
    path.write_text(f"127.0.0.1:{mock_proxy.port}:{USERNAME}:p@ss:w0rd_country-dk,it\n", encoding="utf-8")
    [proxy_url] = load_proxy_list(str(path))
    assert request_once(TARGET_URL, proxy_url).json()["password"] == "p@ss:w0rd_country-dk,it"


# --- aiohttp ---------------------------------------------------------------


def test_async_round_robin_spreads_requests_across_proxies():
    from async_rotation import fetch_all

    with MockProxy() as first, MockProxy() as second:
        source = RoundRobin([first.url(USERNAME, "one"), second.url(USERNAME, "two")])
        bodies = asyncio.run(fetch_all([TARGET_URL] * 4, source, concurrency=4))
        assert [json.loads(b)["url"] for b in bodies] == [TARGET_URL] * 4
        assert len(first.seen) == 2 and len(second.seen) == 2
        assert {r["password"] for r in first.seen} == {"one"}


@pytest.mark.parametrize("reuse, connections", [(False, 3), (True, 1)])
def test_async_connection_reuse(mock_proxy, reuse, connections):
    """Rotation closes each connection after its request; a sticky session may reuse it."""
    from async_rotation import fetch_all

    source = GatewayRotating(mock_proxy.url(USERNAME, "pass321"))
    asyncio.run(fetch_all([TARGET_URL] * 3, source, concurrency=1, reuse_connections=reuse))
    assert len({r["client_port"] for r in mock_proxy.seen}) == connections


def test_async_sticky_retry_on_a_new_session():
    from async_rotation import fetch_all

    with MockProxy(fail_sessions={"aaaa1111"}) as proxy:
        sticky = local_sticky(proxy, "aaaa1111", "bbbb2222")
        [body] = asyncio.run(fetch_all([TARGET_URL], sticky, sleep=FakeAsyncSleep()))
        assert json.loads(body)["session"] == "bbbb2222"


def test_async_pool_skips_a_dead_proxy(mock_proxy, dead_proxy_url):
    from async_rotation import fetch_all

    pool = ProxyPool([dead_proxy_url, mock_proxy.url(USERNAME, "pass321")], max_failures=1, clock=FakeClock())
    bodies = asyncio.run(fetch_all([TARGET_URL] * 3, pool, concurrency=1, timeout=5, sleep=FakeAsyncSleep()))
    assert all(json.loads(b)["username"] == USERNAME for b in bodies)
    assert pool.benched() == [dead_proxy_url]


def test_async_failures_come_back_as_exceptions():
    from async_rotation import fetch_all

    with MockProxy(fail_first=10) as proxy:
        source = GatewayRotating(proxy.url(USERNAME, "pass321"))
        [result] = asyncio.run(fetch_all([TARGET_URL], source, attempts=2, sleep=FakeAsyncSleep()))
        assert isinstance(result, RetriesExhausted)


@pytest.mark.parametrize("url", [TARGET_URL, "https://example.test/ip"])
def test_async_wrong_password_raises_auth_error(url):
    import aiohttp

    async def run(proxy_url):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            return await fetch_with_retry_async(
                session, url, GatewayRotating(proxy_url), sleep=FakeAsyncSleep()
            )

    with MockProxy(password_prefix="right") as proxy:
        with pytest.raises(ProxyAuthError):
            asyncio.run(run(proxy.url(USERNAME, "wrong")))
