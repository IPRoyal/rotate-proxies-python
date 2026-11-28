"""Proxy sources: where the next request gets its proxy URL from.

Every source has the same three methods, so the retry helpers in ``retry.py``
work with any of them:

- ``get()`` returns the proxy URL for the next request
- ``failed(proxy)`` reports that a request through ``proxy`` failed
- ``succeeded(proxy)`` reports that it worked

Two sources use an IPRoyal residential gateway, where the gateway picks the IP:

- ``GatewayRotating``: no session, so a new IP with each request
- ``StickySession``: one IP per session ID; a failure switches to a new ID

Three rotate a list of proxies from any provider in your own code:

- ``RoundRobin``: each proxy in turn
- ``RandomRotator``: a random proxy each time
- ``ProxyPool``: round robin that benches a proxy after repeated failures
"""

from __future__ import annotations

import os
import random
import threading
import time
from typing import Callable, Iterable, Mapping, Optional, Protocol
from urllib.parse import quote

from proxy_config import new_session_id, proxy_url_from_env


class ProxySource(Protocol):
    def get(self) -> str: ...

    def failed(self, proxy: str) -> None: ...

    def succeeded(self, proxy: str) -> None: ...


class NoProxyAvailable(RuntimeError):
    """Raised when every proxy in a pool is benched."""


# --- IPRoyal residential gateway -------------------------------------------


class GatewayRotating:
    """One gateway URL with no session: the gateway picks a new IP each request."""

    def __init__(self, proxy_url: str) -> None:
        self.proxy_url = proxy_url

    def get(self) -> str:
        return self.proxy_url

    def failed(self, proxy: str) -> None:
        pass  # the next request gets a new IP anyway

    def succeeded(self, proxy: str) -> None:
        pass


class StickySession:
    """An IPRoyal sticky session that switches to a new session ID on failure.

    ``url_for_session`` turns a session ID into a full proxy URL, so targeting
    (country, state, city) and the lifetime stay the same across sessions.
    """

    def __init__(
        self,
        url_for_session: Callable[[str], str],
        id_factory: Callable[[], str] = new_session_id,
    ) -> None:
        self._url_for_session = url_for_session
        self._id_factory = id_factory
        self.session_id = id_factory()

    @property
    def proxy_url(self) -> str:
        return self._url_for_session(self.session_id)

    def rotate(self) -> str:
        """Switch to a new session ID (a new IP) and return it."""
        old = self.session_id
        while self.session_id == old:
            self.session_id = self._id_factory()
        return self.session_id

    def get(self) -> str:
        return self.proxy_url

    def failed(self, proxy: str) -> None:
        # Only rotate if the failed request used the current session. With
        # concurrent requests, another task may have rotated already.
        if proxy == self.proxy_url:
            self.rotate()

    def succeeded(self, proxy: str) -> None:
        pass


def iproyal_env(env: Optional[Mapping[str, str]] = None) -> dict:
    """The environment without PROXY_URL, so the IPROYAL_* settings apply.

    Sessions and targeting are IPRoyal password options, so the gateway
    examples always build the URL from IPROYAL_USERNAME and IPROYAL_PASSWORD.
    """
    env = dict(os.environ if env is None else env)
    env.pop("PROXY_URL", None)
    return env


def gateway_rotating_from_env(env: Optional[Mapping[str, str]] = None, **targeting) -> GatewayRotating:
    """A rotating gateway source from the IPROYAL_* settings (no session)."""
    url = proxy_url_from_env(iproyal_env(env), session=None, **targeting)
    return GatewayRotating(url)


def sticky_session_from_env(
    env: Optional[Mapping[str, str]] = None,
    *,
    lifetime: str = "10m",
    id_factory: Callable[[], str] = new_session_id,
    **targeting,
) -> StickySession:
    """A sticky session source from the IPROYAL_* settings.

    Pass targeting as keywords, e.g. ``country="us"`` or ``country="us", state="texas"``.
    """
    clean_env = iproyal_env(env)

    def url_for_session(session_id: str) -> str:
        return proxy_url_from_env(clean_env, session=session_id, lifetime=lifetime, **targeting)

    return StickySession(url_for_session, id_factory)


# --- Your own proxy list ---------------------------------------------------


def parse_proxy_line(line: str) -> Optional[str]:
    """Turn one line of a proxy list into a proxy URL, or None for a blank/comment line.

    Accepted formats:

    - ``http://user:pass@host:port`` (or ``socks5://...``), used as is
    - ``host:port``, which becomes ``http://host:port``
    - ``host:port:user:pass``, which becomes ``http://user:pass@host:port``
    """
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if "://" in line:
        return line
    parts = line.split(":", 3)
    if len(parts) == 2:
        host, port = parts
        return f"http://{host}:{port}"
    if len(parts) == 4:
        host, port, user, password = parts
        return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    raise ValueError(f"can't read proxy line {line!r}: use a URL, host:port or host:port:user:pass")


def load_proxy_list(path: str) -> list[str]:
    """Read a text file with one proxy per line. Blank lines and # comments are skipped."""
    with open(path, encoding="utf-8") as handle:
        proxies = [p for p in (parse_proxy_line(line) for line in handle) if p]
    if not proxies:
        raise ValueError(f"{path} has no proxies in it")
    return proxies


def _checked(proxies: Iterable[str]) -> list[str]:
    proxies = list(proxies)
    if not proxies:
        raise ValueError("the proxy list is empty")
    return proxies


class RoundRobin:
    """Each proxy in turn: 1, 2, 3, 1, 2, 3, ..."""

    def __init__(self, proxies: Iterable[str]) -> None:
        self.proxies = _checked(proxies)
        self._next = 0
        self._lock = threading.Lock()

    def get(self) -> str:
        with self._lock:
            proxy = self.proxies[self._next]
            self._next = (self._next + 1) % len(self.proxies)
            return proxy

    def failed(self, proxy: str) -> None:
        pass

    def succeeded(self, proxy: str) -> None:
        pass


class RandomRotator:
    """A random proxy for each request, as in the guide's ``random.choice``.

    Pass ``rng=random.Random(seed)`` for a repeatable order (the tests do).
    """

    def __init__(self, proxies: Iterable[str], rng: Optional[random.Random] = None) -> None:
        self.proxies = _checked(proxies)
        self._rng = rng or random.Random()

    def get(self) -> str:
        return self._rng.choice(self.proxies)

    def failed(self, proxy: str) -> None:
        pass

    def succeeded(self, proxy: str) -> None:
        pass


class ProxyPool:
    """Round robin that benches a proxy after ``max_failures`` failures in a row.

    A benched proxy sits out for ``cooldown`` seconds, then rejoins with a
    clean record. A success resets a proxy's failure count. If every proxy is
    benched, ``get()`` raises ``NoProxyAvailable``.
    """

    def __init__(
        self,
        proxies: Iterable[str],
        *,
        max_failures: int = 3,
        cooldown: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_failures < 1:
            raise ValueError("max_failures must be at least 1")
        self.proxies = _checked(proxies)
        self.max_failures = max_failures
        self.cooldown = cooldown
        self._clock = clock
        self._failures = {proxy: 0 for proxy in self.proxies}
        self._benched_until: dict[str, float] = {}
        self._next = 0
        self._lock = threading.Lock()

    def _release_rested(self, now: float) -> None:
        for proxy, until in list(self._benched_until.items()):
            if now >= until:
                del self._benched_until[proxy]
                self._failures[proxy] = 0

    def get(self) -> str:
        with self._lock:
            now = self._clock()
            self._release_rested(now)
            for _ in range(len(self.proxies)):
                proxy = self.proxies[self._next]
                self._next = (self._next + 1) % len(self.proxies)
                if proxy not in self._benched_until:
                    return proxy
            wait = min(self._benched_until.values()) - now
            raise NoProxyAvailable(
                f"all {len(self.proxies)} proxies are benched; the first one is back in {wait:.0f}s"
            )

    def failed(self, proxy: str) -> None:
        with self._lock:
            if proxy not in self._failures or proxy in self._benched_until:
                return
            self._failures[proxy] += 1
            if self._failures[proxy] >= self.max_failures:
                self._benched_until[proxy] = self._clock() + self.cooldown

    def succeeded(self, proxy: str) -> None:
        with self._lock:
            if proxy in self._failures:
                self._failures[proxy] = 0

    def benched(self) -> list[str]:
        """Proxies sitting out right now."""
        with self._lock:
            self._release_rested(self._clock())
            return [p for p in self.proxies if p in self._benched_until]

    def healthy(self) -> list[str]:
        """Proxies in rotation right now."""
        benched = set(self.benched())
        return [p for p in self.proxies if p not in benched]
