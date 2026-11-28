"""Concurrent requests with aiohttp, rotating proxies and retrying failures.

aiohttp takes the proxy on each request, so every request can use a
different proxy from the same source as the sync examples: the IPRoyal
gateway (rotating or sticky) or your own proxy list.

aiohttp keeps connections open for reuse by default, and requests sent
through one open HTTPS tunnel share its exit IP. For rotation,
``fetch_all`` closes each connection after its request (``force_close``).
Pass ``reuse_connections=True`` for a sticky session, where one IP is the point.

    python examples/async_rotation.py
"""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import aiohttp

from proxy_config import load_dotenv_if_present
from retry import fetch_with_retry_async, proxy_label
from rotation import (
    ProxyPool,
    ProxySource,
    gateway_rotating_from_env,
    load_proxy_list,
    sticky_session_from_env,
)

IP_CHECK_URL = "https://ipv4.icanhazip.com"


async def fetch_all(
    urls: list[str],
    source: ProxySource,
    *,
    concurrency: int = 5,
    timeout: float = 30,
    reuse_connections: bool = False,
    **retry_options,
) -> list:
    """Fetch ``urls`` concurrently, each through a proxy from ``source``.

    Returns one item per URL, in order: the response body, or the exception
    if every attempt failed.
    """
    limit = asyncio.Semaphore(concurrency)
    connector = aiohttp.TCPConnector(force_close=not reuse_connections)
    client_timeout = aiohttp.ClientTimeout(total=timeout)

    async with aiohttp.ClientSession(connector=connector, timeout=client_timeout) as session:

        async def one(url: str) -> str:
            async with limit:
                return await fetch_with_retry_async(session, url, source, **retry_options)

        return await asyncio.gather(*(one(url) for url in urls), return_exceptions=True)


def print_results(title: str, results: list) -> None:
    print(title)
    for number, result in enumerate(results, start=1):
        text = result.strip() if isinstance(result, str) else f"failed: {result}"
        print(f"  {number}. {text}")


async def main() -> None:
    load_dotenv_if_present()
    urls = [IP_CHECK_URL] * 5

    rotating = gateway_rotating_from_env()
    print_results("Rotating gateway, 5 concurrent requests:", await fetch_all(urls, rotating))

    sticky = sticky_session_from_env(lifetime="10m")
    results = await fetch_all(urls, sticky, reuse_connections=True)
    print_results(f"\nSticky session {sticky.session_id}, 5 concurrent requests:", results)

    path = os.environ.get("PROXY_LIST") or "proxies.txt"
    if os.path.exists(path):
        pool = ProxyPool(load_proxy_list(path), max_failures=2, cooldown=300)
        results = await fetch_all(urls * 2, pool, attempts=3)
        print_results(f"\nProxy pool from {path}, 10 concurrent requests:", results)
        benched = pool.benched()
        print(f"Benched now: {', '.join(proxy_label(p) for p in benched) if benched else 'none'}")


if __name__ == "__main__":
    asyncio.run(main())
