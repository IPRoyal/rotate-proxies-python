"""Country targeting with a sticky session: one US IP for a multi-step flow.

A flow such as sign in, then browse, then check out needs the same IP for
every step. The script runs a three-step flow on one sticky session with
``_country-us`` and checks that every step left from the same IP.

If a step fails, retrying only that step on a new IP would split the flow
across two IPs. So the whole flow starts over on a new session ID, with a
fresh cookie jar.

    python examples/sticky_country_session.py        # US
    python examples/sticky_country_session.py de     # Germany
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import requests

from proxy_config import load_dotenv_if_present
from retry import RetriesExhausted, RetryableError, request_once, with_retry
from rotation import sticky_session_from_env

GEO_CHECK_URL = "https://ipinfo.io/json"
IP_CHECK_URL = "https://ipv4.icanhazip.com"


def run_flow(proxy_url: str) -> dict:
    """Three requests on one session; every step must exit from the same IP."""
    with requests.Session() as session:
        first = request_once(GEO_CHECK_URL, proxy_url, session=session).json()
        ips = [first.get("ip")]
        for _ in range(2):
            ips.append(request_once(IP_CHECK_URL, proxy_url, session=session).text.strip())
    if len(set(ips)) != 1:
        raise RetryableError(f"the IP changed mid-flow: {', '.join(ips)}")
    return {"ip": ips[0], "country": first.get("country"), "city": first.get("city"), "steps": len(ips)}


def main() -> None:
    load_dotenv_if_present()
    country = sys.argv[1].lower() if len(sys.argv) > 1 else "us"
    sticky = sticky_session_from_env(lifetime="30m", country=country, state=None, city=None)
    print(f"Session {sticky.session_id}, country {country.upper()}, lifetime 30m")

    def on_retry(attempt: int, proxy: str, reason: str, wait: float) -> None:
        print(f"  flow attempt {attempt} failed ({reason}); new session {sticky.session_id} in {wait:.1f}s")

    try:
        result = with_retry(run_flow, sticky, attempts=3, on_retry=on_retry)
    except RetriesExhausted as error:
        sys.exit(str(error))
    print(
        f"{result['steps']} steps on session {sticky.session_id}, all from {result['ip']} "
        f"({result['city']}, {result['country']})"
    )


if __name__ == "__main__":
    main()
