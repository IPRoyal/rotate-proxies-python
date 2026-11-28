"""Rotate on failure: retry a failed request with a new IP, with backoff.

Rotating gateway: each retry is a new request, so it gets a new IP.
Sticky session: a failure switches to a new session ID, which means a new IP.

Retries cover connection errors, timeouts, 429 and 5xx answers. A 429 with a
Retry-After header waits at least that long. Check the target site's terms
before you send it automated traffic.

    python examples/retry_on_failure.py                      # the IP check URL
    python examples/retry_on_failure.py https://example.com/
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from proxy_config import load_dotenv_if_present
from retry import RetriesExhausted, fetch_with_retry
from rotation import StickySession, gateway_rotating_from_env, sticky_session_from_env

IP_CHECK_URL = "https://ipv4.icanhazip.com"


def main() -> None:
    load_dotenv_if_present()
    url = sys.argv[1] if len(sys.argv) > 1 else IP_CHECK_URL

    def on_retry(attempt: int, proxy: str, reason: str, wait: float) -> None:
        print(f"  attempt {attempt} failed ({reason}); retrying in {wait:.1f}s")

    print("Rotating gateway, up to 4 attempts:")
    rotating = gateway_rotating_from_env()
    try:
        response = fetch_with_retry(url, rotating, attempts=4, on_retry=on_retry)
        print(f"  HTTP {response.status_code}, {len(response.content)} bytes")
    except RetriesExhausted as error:
        print(f"  {error}")

    sticky: StickySession = sticky_session_from_env(lifetime="10m")
    print(f"\nSticky session {sticky.session_id}, up to 4 attempts:")

    def on_sticky_retry(attempt: int, proxy: str, reason: str, wait: float) -> None:
        on_retry(attempt, proxy, reason, wait)
        print(f"  new session: {sticky.session_id}")

    try:
        response = fetch_with_retry(url, sticky, attempts=4, on_retry=on_sticky_retry)
        print(f"  HTTP {response.status_code} on session {sticky.session_id}")
    except RetriesExhausted as error:
        print(f"  {error}")


if __name__ == "__main__":
    main()
