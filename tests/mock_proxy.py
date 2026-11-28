"""A tiny local HTTP proxy for offline tests.

It answers plain-HTTP proxy requests itself (it never connects anywhere),
asks for credentials with a 407 when they're missing or wrong, and echoes
what it received as JSON so tests can check the client's proxy settings.

Test switches:

- ``fail_first=n``: the first n requests get ``fail_status`` (default 503)
- ``fail_sessions={"ab12cd34"}``: requests whose password carries one of
  these IPRoyal session IDs get ``fail_status``
- ``retry_after="2"``: add a Retry-After header to the failures
- ``password_prefix="pass"``: answer 407 when the password doesn't start with it

CONNECT (HTTPS) requests get a 407 without valid credentials and a 502
otherwise: the mock doesn't open tunnels.
"""

from __future__ import annotations

import base64
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterable, Optional

_SESSION_RE = re.compile(r"_session-([A-Za-z0-9]{8})")


class _Handler(BaseHTTPRequestHandler):
    server_version = "MockProxy/1.0"
    protocol_version = "HTTP/1.1"  # keep-alive, so connection reuse is visible

    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status: int, body: bytes = b"", headers: Optional[dict] = None) -> None:
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _credentials(self) -> Optional[tuple]:
        auth = self.headers.get("Proxy-Authorization")
        if not auth:
            return None
        scheme, _, encoded = auth.partition(" ")
        if scheme != "Basic":
            return None
        username, _, password = base64.b64decode(encoded).decode("utf-8").partition(":")
        prefix = self.server.password_prefix
        if prefix is not None and not password.startswith(prefix):
            return None
        return username, password

    def _ask_for_credentials(self) -> None:
        self._send(407, headers={"Proxy-Authenticate": 'Basic realm="mock"'})

    def do_CONNECT(self):
        if self._credentials() is None:
            self._ask_for_credentials()
        else:
            self._send(502)
        self.close_connection = True

    def do_GET(self):
        credentials = self._credentials()
        if credentials is None:
            self._ask_for_credentials()
            return
        username, password = credentials
        match = _SESSION_RE.search(password)
        session = match.group(1) if match else None
        server = self.server
        with server.lock:
            server.count += 1
            failing = server.count <= server.fail_first or session in server.fail_sessions
            record = {
                "url": self.path,
                "username": username,
                "password": password,
                "session": session,
                "client_port": self.client_address[1],
                "status": server.fail_status if failing else 200,
            }
            server.seen.append(record)
        if failing:
            headers = {"Retry-After": server.retry_after} if server.retry_after else None
            self._send(server.fail_status, headers=headers)
            return
        body = json.dumps(record).encode()
        self._send(200, body, {"Content-Type": "application/json"})


class MockProxy:
    def __init__(
        self,
        *,
        fail_first: int = 0,
        fail_sessions: Iterable[str] = (),
        fail_status: int = 503,
        retry_after: Optional[str] = None,
        password_prefix: Optional[str] = None,
    ) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.seen = []
        self.server.lock = threading.Lock()
        self.server.count = 0
        self.server.fail_first = fail_first
        self.server.fail_sessions = set(fail_sessions)
        self.server.fail_status = fail_status
        self.server.retry_after = retry_after
        self.server.password_prefix = password_prefix
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def seen(self) -> list:
        return self.server.seen

    def url(self, username: str, password: str) -> str:
        return f"http://{username}:{password}@127.0.0.1:{self.port}"

    def __enter__(self) -> "MockProxy":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
