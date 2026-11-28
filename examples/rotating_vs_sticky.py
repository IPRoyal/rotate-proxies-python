"""Gateway rotation with IPRoyal residential proxies: rotating vs sticky.

Rotating: no session in the password, so the gateway gives each request a
new IP. Sticky: an 8-character session ID keeps one IP for the lifetime you
set. The script sends five requests in each mode and prints the exit IPs
side by side.

This example uses the IPROYAL_* settings. PROXY_URL is ignored here because
sessions are an IPRoyal password option.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from proxy_config import load_dotenv_if_present
from retry import request_once
from rotation import ProxySource, gateway_rotating_from_env, sticky_session_from_env

IP_CHECK_URL = "https://ipv4.icanhazip.com"
REQUESTS_PER_MODE = 5


def exit_ips(source: ProxySource, count: int, url: str = IP_CHECK_URL) -> list[str]:
    """Send ``count`` requests through ``source`` and return the exit IP of each.

    ``request_once`` without a session opens a new connection per request.
    Requests sent through one open HTTPS tunnel would all share its exit IP.
    """
    return [request_once(url, source.get()).text.strip() for _ in range(count)]


def main() -> None:
    load_dotenv_if_present()

    rotating = gateway_rotating_from_env()
    sticky = sticky_session_from_env(lifetime="10m")

    rotating_ips = exit_ips(rotating, REQUESTS_PER_MODE)
    sticky_ips = exit_ips(sticky, REQUESTS_PER_MODE)

    print(f"{'Request':<9}{'Rotating (no session)':<24}Sticky (session {sticky.session_id}, 10m)")
    for number, (a, b) in enumerate(zip(rotating_ips, sticky_ips), start=1):
        print(f"{number:<9}{a:<24}{b}")
    print(
        f"\nDistinct IPs: rotating {len(set(rotating_ips))} of {REQUESTS_PER_MODE}, "
        f"sticky {len(set(sticky_ips))} of {REQUESTS_PER_MODE}"
    )


if __name__ == "__main__":
    main()
