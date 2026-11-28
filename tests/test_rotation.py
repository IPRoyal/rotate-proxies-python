"""Proxy sources: gateway sessions, list rotation and the failure pool."""

import itertools
import random

import pytest

from conftest import FakeClock
from rotation import (
    GatewayRotating,
    NoProxyAvailable,
    ProxyPool,
    RandomRotator,
    RoundRobin,
    StickySession,
    gateway_rotating_from_env,
    load_proxy_list,
    parse_proxy_line,
    sticky_session_from_env,
)

ENV = {
    "IPROYAL_USERNAME": "user",
    "IPROYAL_PASSWORD": "pass",
    "IPROYAL_SESSION": "zzzz9999",  # ignored: the examples choose the mode in code
    "PROXY_URL": "http://other:proxy@10.0.0.1:8080",  # ignored by the gateway sources
}
PROXIES = ["http://a:1@10.0.0.1:8000", "http://b:2@10.0.0.2:8000", "http://c:3@10.0.0.3:8000"]


def ids(*values):
    """A session ID factory that hands out the given IDs in order."""
    return iter(values).__next__


# --- Gateway ---------------------------------------------------------------


def test_rotating_gateway_has_no_session_and_ignores_proxy_url():
    source = gateway_rotating_from_env(ENV)
    assert source.get() == "http://user:pass@geo.iproyal.com:12321"
    source.failed(source.get())
    assert source.get() == "http://user:pass@geo.iproyal.com:12321"


def test_rotating_gateway_keeps_country_targeting():
    source = gateway_rotating_from_env(ENV, country="us")
    assert source.get() == "http://user:pass_country-us@geo.iproyal.com:12321"


def test_sticky_session_url_follows_iproyal_syntax():
    sticky = sticky_session_from_env(ENV, lifetime="30m", country="us", id_factory=ids("ab12CD34"))
    assert sticky.session_id == "ab12CD34"
    assert sticky.get() == (
        "http://user:pass_country-us_session-ab12CD34_lifetime-30m@geo.iproyal.com:12321"
    )


def test_sticky_session_keeps_its_id_until_a_failure():
    sticky = sticky_session_from_env(ENV, id_factory=ids("aaaa1111", "bbbb2222"))
    first = sticky.get()
    sticky.succeeded(first)
    assert sticky.get() == first
    sticky.failed(first)
    assert sticky.session_id == "bbbb2222"
    assert "_session-bbbb2222_lifetime-10m@" in sticky.get()


def test_sticky_rotate_never_reuses_the_same_id():
    sticky = StickySession(lambda sid: sid, ids("aaaa1111", "aaaa1111", "cccc3333"))
    assert sticky.rotate() == "cccc3333"


def test_sticky_failure_from_an_old_session_does_not_rotate_twice():
    """With concurrent requests, two can fail on the same session: one rotation is enough."""
    sticky = StickySession(lambda sid: f"url-{sid}", ids("aaaa1111", "bbbb2222", "cccc3333"))
    old = sticky.get()
    sticky.failed(old)
    sticky.failed(old)
    assert sticky.session_id == "bbbb2222"


def test_sticky_session_with_real_ids_is_valid():
    sticky = sticky_session_from_env(ENV)
    before = sticky.session_id
    sticky.rotate()
    assert len(sticky.session_id) == 8 and sticky.session_id.isalnum()
    assert sticky.session_id != before


# --- Proxy list ------------------------------------------------------------


@pytest.mark.parametrize(
    "line, expected",
    [
        ("http://u:p@1.2.3.4:8080", "http://u:p@1.2.3.4:8080"),
        ("socks5://u:p@1.2.3.4:1080\n", "socks5://u:p@1.2.3.4:1080"),
        ("1.2.3.4:8080", "http://1.2.3.4:8080"),
        ("1.2.3.4:8080:user:p@ss:word", "http://user:p%40ss%3Aword@1.2.3.4:8080"),
        ("   ", None),
        ("# a comment", None),
    ],
)
def test_parse_proxy_line(line, expected):
    assert parse_proxy_line(line) == expected


def test_parse_proxy_line_rejects_unknown_formats():
    with pytest.raises(ValueError):
        parse_proxy_line("1.2.3.4:8080:user")


def test_load_proxy_list(tmp_path):
    path = tmp_path / "proxies.txt"
    path.write_text("# mine\nhttp://u:p@1.1.1.1:80\n\n2.2.2.2:81:u:p\n", encoding="utf-8")
    assert load_proxy_list(str(path)) == ["http://u:p@1.1.1.1:80", "http://u:p@2.2.2.2:81"]


def test_load_proxy_list_needs_at_least_one_proxy(tmp_path):
    path = tmp_path / "proxies.txt"
    path.write_text("# nothing yet\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no proxies"):
        load_proxy_list(str(path))


def test_example_proxy_file_parses():
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert len(load_proxy_list(os.path.join(root, "proxies.example.txt"))) == 3


def test_round_robin_cycles_in_order():
    source = RoundRobin(PROXIES)
    assert [source.get() for _ in range(7)] == list(itertools.islice(itertools.cycle(PROXIES), 7))


def test_random_rotator_is_repeatable_with_a_seed():
    first = RandomRotator(PROXIES, rng=random.Random(42))
    second = RandomRotator(PROXIES, rng=random.Random(42))
    picks = [first.get() for _ in range(20)]
    assert picks == [second.get() for _ in range(20)]
    reference = random.Random(42)
    assert picks == [reference.choice(PROXIES) for _ in range(20)]
    assert set(picks) == set(PROXIES)


@pytest.mark.parametrize("source", [RoundRobin, RandomRotator, ProxyPool])
def test_empty_list_is_an_error(source):
    with pytest.raises(ValueError):
        source([])


# --- Failure pool ----------------------------------------------------------


def test_pool_benches_a_proxy_after_max_failures():
    clock = FakeClock()
    pool = ProxyPool(PROXIES, max_failures=2, cooldown=60, clock=clock)
    bad = PROXIES[1]
    pool.failed(bad)
    assert pool.benched() == []
    pool.failed(bad)
    assert pool.benched() == [bad]
    assert [pool.get() for _ in range(4)] == [PROXIES[0], PROXIES[2], PROXIES[0], PROXIES[2]]


def test_success_resets_the_failure_count():
    pool = ProxyPool(PROXIES, max_failures=2, clock=FakeClock())
    pool.failed(PROXIES[0])
    pool.succeeded(PROXIES[0])
    pool.failed(PROXIES[0])
    assert pool.benched() == []


def test_benched_proxy_returns_after_the_cooldown():
    clock = FakeClock()
    pool = ProxyPool(PROXIES, max_failures=1, cooldown=60, clock=clock)
    pool.failed(PROXIES[0])
    clock.now += 59
    assert pool.benched() == [PROXIES[0]]
    clock.now += 1
    assert pool.benched() == []
    assert pool.healthy() == PROXIES
    # It comes back with a clean record: one new failure benches it again.
    pool.failed(PROXIES[0])
    assert pool.benched() == [PROXIES[0]]


def test_all_benched_raises_with_the_wait():
    clock = FakeClock()
    pool = ProxyPool(PROXIES[:2], max_failures=1, cooldown=120, clock=clock)
    pool.failed(PROXIES[0])
    clock.now += 30
    pool.failed(PROXIES[1])
    with pytest.raises(NoProxyAvailable, match="back in 90s"):
        pool.get()


def test_failures_from_unknown_or_benched_proxies_are_ignored():
    clock = FakeClock()
    pool = ProxyPool(PROXIES, max_failures=1, cooldown=60, clock=clock)
    pool.failed("http://not-in-the-pool:1")
    pool.failed(PROXIES[0])
    clock.now += 50
    pool.failed(PROXIES[0])  # already benched: the cooldown doesn't restart
    clock.now += 10
    assert pool.benched() == []


def test_gateway_rotating_source_is_a_plain_url():
    assert GatewayRotating("http://u:p@h:1").get() == "http://u:p@h:1"
