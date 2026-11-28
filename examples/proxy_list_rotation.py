"""Rotate your own proxy list: round robin, random, and a pool that benches failures.

Works with proxies from any provider. Put one proxy per line in proxies.txt
(see proxies.example.txt), or point PROXY_LIST at another file:

    python examples/proxy_list_rotation.py
    python examples/proxy_list_rotation.py my-proxies.txt
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from proxy_config import load_dotenv_if_present
from retry import RetriesExhausted, RetryableError, fetch_with_retry, proxy_label, request_once
from rotation import NoProxyAvailable, ProxyPool, RandomRotator, RoundRobin, load_proxy_list

IP_CHECK_URL = "https://ipv4.icanhazip.com"
REQUESTS = 6


def show(name: str, source) -> None:
    """Send REQUESTS requests through ``source`` with no retries, one line each."""
    print(f"\n{name}")
    for number in range(1, REQUESTS + 1):
        proxy = source.get()
        try:
            ip = request_once(IP_CHECK_URL, proxy, timeout=15).text.strip()
        except RetryableError as error:
            ip = f"failed ({error.reason})"
        print(f"  {number}. {proxy_label(proxy):<24} -> {ip}")


def print_retry(attempt: int, proxy: str, reason: str, wait: float) -> None:
    print(f"     attempt {attempt} via {proxy_label(proxy)} failed ({reason}); next proxy in {wait:.1f}s")


def main() -> None:
    load_dotenv_if_present()
    path = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PROXY_LIST") or "proxies.txt"
    if not os.path.exists(path):
        sys.exit(f"{path} not found. Copy proxies.example.txt to proxies.txt and add your proxies.")
    proxies = load_proxy_list(path)
    print(f"Loaded {len(proxies)} proxies from {path}")

    show("Round robin: each proxy in turn", RoundRobin(proxies))
    show("Random: a random proxy each time", RandomRotator(proxies))

    # A proxy that fails twice in a row sits out for five minutes.
    pool = ProxyPool(proxies, max_failures=2, cooldown=300)
    print("\nPool with retries: a failed request moves on to the next proxy")
    for number in range(1, REQUESTS + 1):
        try:
            ip = fetch_with_retry(
                IP_CHECK_URL, pool, timeout=15, attempts=3, on_retry=print_retry
            ).text.strip()
            print(f"  {number}. exit IP {ip}")
        except (RetriesExhausted, NoProxyAvailable) as error:
            print(f"  {number}. {error}")
    benched = pool.benched()
    print(f"\nBenched now: {', '.join(proxy_label(p) for p in benched) if benched else 'none'}")


if __name__ == "__main__":
    main()
