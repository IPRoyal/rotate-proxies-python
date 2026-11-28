"""Live check through IPRoyal residential proxies.

Run it before publishing and after any change:

    python scripts/live_check.py

It needs IPROYAL_USERNAME and IPROYAL_PASSWORD (a sub-user with a small
traffic cap is enough). It makes about 25 small requests. Exits with 1 if
any check fails.
"""

from __future__ import annotations

import asyncio
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "examples"))

from async_rotation import fetch_all  # noqa: E402
from proxy_config import build_proxy_url, load_dotenv_if_present  # noqa: E402
from retry import ProxyAuthError, fetch_with_retry  # noqa: E402
from rotating_vs_sticky import IP_CHECK_URL, exit_ips  # noqa: E402
from rotation import GatewayRotating, gateway_rotating_from_env, sticky_session_from_env  # noqa: E402
from sticky_country_session import run_flow  # noqa: E402


def main() -> int:
    load_dotenv_if_present()
    failures = []

    def check(ok: bool, message: str) -> None:
        print(("ok    " if ok else "FAIL  ") + message)
        if not ok:
            failures.append(message)

    rotating = gateway_rotating_from_env(state=None, city=None)
    rotating_ips = exit_ips(rotating, 5)
    check(len(set(rotating_ips)) > 1, f"rotating, 5 requests: {', '.join(rotating_ips)}")

    sticky = sticky_session_from_env(lifetime="5m", state=None, city=None)
    sticky_ips = exit_ips(sticky, 5)
    check(len(set(sticky_ips)) == 1, f"sticky {sticky.session_id}, 5 requests: {', '.join(sticky_ips)}")

    sticky.rotate()
    new_ip = exit_ips(sticky, 1)[0]
    check(new_ip != sticky_ips[0], f"new session {sticky.session_id}: {new_ip}")

    us = sticky_session_from_env(lifetime="5m", country="us", state=None, city=None)
    flow = run_flow(us.get())
    check(flow["country"] == "US", f"country-us sticky flow: {flow['steps']} steps from {flow['ip']} ({flow['country']})")

    response = fetch_with_retry(IP_CHECK_URL, rotating, attempts=3)
    check(response.status_code == 200, f"fetch_with_retry through the gateway: HTTP {response.status_code}")

    async_rotating = asyncio.run(fetch_all([IP_CHECK_URL] * 3, rotating))
    check(all(isinstance(r, str) for r in async_rotating), f"aiohttp rotating: {async_rotating}")

    async_sticky_source = sticky_session_from_env(lifetime="5m", state=None, city=None)
    async_sticky = asyncio.run(fetch_all([IP_CHECK_URL] * 3, async_sticky_source, reuse_connections=True))
    async_sticky_ips = {r.strip() for r in async_sticky if isinstance(r, str)}
    check(len(async_sticky_ips) == 1 and len(async_sticky) == 3, f"aiohttp sticky: {async_sticky_ips}")

    wrong = GatewayRotating(build_proxy_url(os.environ.get("IPROYAL_USERNAME", "x"), "wrong-password"))
    try:
        fetch_with_retry(IP_CHECK_URL, wrong, attempts=3)
        check(False, "wrong password: the request went through")
    except ProxyAuthError:
        check(True, "wrong password: ProxyAuthError, no retries")
    except Exception as exc:  # report what came back instead
        check(False, f"wrong password: {type(exc).__name__}: {exc}")

    if failures:
        print(f"\n{len(failures)} live check(s) failed.")
        return 1
    print("\nAll live checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
