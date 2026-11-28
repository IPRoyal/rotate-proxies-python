import os
import socket
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "examples"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mock_proxy import MockProxy  # noqa: E402

# A plain-HTTP target, so clients send the request to the proxy as-is
# instead of opening a CONNECT tunnel. The mock proxy answers it itself.
TARGET_URL = "http://example.test/ip"


@pytest.fixture
def mock_proxy():
    with MockProxy() as proxy:
        yield proxy


@pytest.fixture
def dead_proxy_url():
    """A proxy URL on a local port nothing listens on, so connecting fails at once."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://user:pass@127.0.0.1:{port}"


class FakeSleep:
    """Records the waits instead of sleeping."""

    def __init__(self) -> None:
        self.waits = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


class FakeAsyncSleep(FakeSleep):
    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now
